"""Test the driver binding against the fake library. Started by check.sh, inside its sandbox."""
import collections
import glob
import hashlib
import os
import re
import resource
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import time

RELEASE = "--release" in sys.argv
WORK = os.getcwd()
# A dump keeps a crashed program, and with a real driver its context, until the collector is done, which can take a
# minute. 1 is the kernel's "do not even start the collector" when dumps go to a pipe. A build
# environment may have set the limit to 0 already, and nobody can raise it again.
# RLIM_INFINITY is -1 on Linux, so min(1, hard) can restore unlimited dumps.
cap = 0 if resource.getrlimit(resource.RLIMIT_CORE)[1] == 0 else 1
resource.setrlimit(resource.RLIMIT_CORE, (cap, cap))
FROZEN = {"dequant": "signed-mul", "offset": "signed-add",
          "unsigned_weight": "unsigned-mul", "unsigned_offset": "unsigned-add"}
OLD = ["cuCtxCreate", "cuCtxDestroy", "cuMemAlloc", "cuMemFree", "cuMemcpyHtoD", "cuMemcpyDtoH"]
LOCK = "k80_fake_driver"
# Handles are opaque pointers in C and u64 in Blood: the same register, never dereferenced.
HANDLES = {"cuCtxDestroy_v2": 0, "cuModuleUnload": 0, "cuModuleGetFunction": 1, "cuLaunchKernel": 0}
CONTEXT, MODULE, FUNCTION = "0xc0a7e87000000001", "0x90d01e0000000002", "0xf0c7104000000003"
Q, X, OUT = "0x700500000100", "0x700600010100", "0x700700020100"

tally = collections.OrderedDict()


def check(group, ok, what):
    passed, total = tally.get(group, (0, 0))
    tally[group] = (passed + bool(ok), total + 1)
    if not ok:
        print(f"FAIL {group}: {what}")
    return ok


def sh(*command, cwd=WORK, ok=True, env=None):
    started = time.monotonic()
    done = subprocess.run(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if "--times" in sys.argv:
        print(f"{time.monotonic() - started:6.1f} s  {' '.join(command)[:100]}")
    if ok and done.returncode:
        sys.exit(f"{' '.join(command)} exited {done.returncode}\n{done.stdout[-3000:]}")
    return done.stdout if ok else done


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


# --- The outer sandbox

def isolation():
    masked = []
    for folder in ("/usr/lib", "/usr/lib32", "/usr/local/lib", "/opt"):
        for path, folders, files in os.walk(folder):
            if path.count("/") - folder.count("/") >= 3:
                folders.clear()
            masked += [os.path.join(path, f) for f in files
                       if re.match(r"lib(cuda|nvidia.*|nvcuvid)\.so", f)]
    readable = [p for p in masked if os.path.exists(p) and os.stat(p).st_size]
    check("isolation", not readable, f"readable NVIDIA libraries {readable[:3]}")
    nodes = [n for n in os.listdir("/dev") if "nvidia" in n or n in ("dri", "kfd")]
    check("isolation", not nodes, f"device nodes {nodes}")
    with open("/proc/net/dev") as f:
        links = [line.split(":")[0].strip() for line in f if ":" in line]
    check("isolation", links == ["lo"], f"network links {links}")
    check("isolation", "SSH_AUTH_SOCK" not in os.environ, "SSH agent")
    print(f"sandbox: {len(masked)} NVIDIA library names masked")


# --- Builds

def link_stub(names):
    """What the linker sees. It has the names, does nothing and is not on any run-time path."""
    path = f"{WORK}/driver/cuda/link/libk80_cuda_link.so"
    source = write(f"{WORK}/tmp/stub.c", "".join(f"int {n}(void) {{ return 34; }}\n" for n in names))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sh("clang", "-shared", "-fPIC", "-nostdlib", "-Wl,-soname,libcuda.so.1", "-o", path, source)


def fake(folder, exports):
    """The fake, exporting only the given names."""
    script = write(f"{WORK}/tmp/exports", "{ global: " + " ".join(n + ";" for n in exports) + " local: *; };\n")
    os.makedirs(f"{WORK}/{folder}", exist_ok=True)
    sh("clang", "-shared", f"-Wl,--version-script={script}", "-Wl,-soname,libcuda.so.1", "-Wl,-z,now",
       "-o", f"{WORK}/{folder}/libcuda.so.1", f"{WORK}/tmp/fake.o")


def blood(*command, ok=True):
    # The compiler can reuse the wrong object when two revisions differ only
    # in the order of their constants. Keep both its stores private to this call.
    with tempfile.TemporaryDirectory(dir=f"{WORK}/tmp") as home:
        tree = shutil.copytree(f"{WORK}/driver", f"{home}/driver",
                               ignore=shutil.ignore_patterns(".blood", "__pycache__"))
        env = {key: value for key, value in os.environ.items()
               if key not in ("BLOOD_DB", "BLOOD_DAEMON", "LD_PRELOAD")}
        env.update(HOME=home, XDG_CACHE_HOME=f"{home}/cache", BLOOD_NO_VERDICT_CACHE="1")
        return sh("blood", *command, cwd=tree, ok=ok, env=env)


def cubins():
    """The four frozen images, from the frozen emitter, checked against the reference hashes."""
    sh("blood", "build", "--dev", "sm37.main", "-o", "./emit", cwd=f"{WORK}/emitter")
    with open(f"{WORK}/reference.sha256") as f:
        wanted = {name.strip().removesuffix(".cubin"): digest for digest, name in (line.split() for line in f)}
    images = []
    for name, op in FROZEN.items():
        data = subprocess.run([f"{WORK}/emitter/emit", name], stdout=subprocess.PIPE, check=True).stdout
        if hashlib.sha256(data).hexdigest() != wanted[name]:
            sys.exit(f"{name}.cubin differs from the frozen reference")
        path = f"{WORK}/tmp/{name}.cubin"
        with open(path, "wb") as f:
            f.write(data)
        images.append((path, name, op, False))
    for path in sorted(glob.glob(f"{WORK}/cubins/*.cubin")):
        with open(path.removesuffix(".cubin") + ".op") as f:
            images.append((path, os.path.basename(path).removesuffix(".cubin"), f.read().strip(), True))
    return images


# --- One run of the smoke program

Run = collections.namedtuple("Run", "code out err calls log")
NEEDED = {"libc.so.6", "libm.so.6"}


def box(program, libraries, extra=()):
    """A root with the loader, the C library, the program and the given folders. No PATH, no cache."""
    command = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
               "--ro-bind", "/usr/lib/ld-linux-x86-64.so.2", "/lib64/ld-linux-x86-64.so.2",
               "--proc", "/proc", "--dev", "/dev", "--ro-bind", program, "/smoke"]
    for name in sorted(NEEDED):
        command += ["--ro-bind", f"/usr/lib/{name}", f"/usr/lib/{name}"]
    for source, target in libraries:
        command += ["--ro-bind", source, target]
    return command + list(extra)


def smoke(args, fake_dir="fake", image=None, fault=None, op=None, system=None, program="smoke", patience=20):
    log = f"{WORK}/tmp/log"
    os.makedirs(log, exist_ok=True)
    if os.path.exists(f"{log}/calls"):
        os.remove(f"{log}/calls")
    libraries = [(f"{WORK}/{fake_dir}", "/fake")] if fake_dir else []
    if system:
        libraries.append((f"{WORK}/{system}/libcuda.so.1", "/usr/lib/libcuda.so.1"))
    extra = ["--bind", log, "/log", "--setenv", "FAKE_CUDA_LOG", "/log/calls"]
    if fake_dir:
        extra += ["--setenv", "LD_LIBRARY_PATH", "/fake"]
    if image:
        extra += ["--ro-bind", image, "/image"]
    if fault:
        extra += ["--setenv", "FAKE_CUDA_FAULT", fault]
    if op:
        extra += ["--setenv", "FAKE_CUDA_OP", op]
    try:
        done = subprocess.run(box(f"{WORK}/{program}", libraries, extra) + ["/smoke", *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=patience)
    except subprocess.TimeoutExpired:
        done = subprocess.CompletedProcess([], "timeout", "", f"no answer in {patience} s")
    lines = []
    if os.path.exists(f"{log}/calls"):
        with open(f"{log}/calls") as f:
            lines = f.read().splitlines()
    calls = [line for line in lines if line.startswith(("cu", "old "))]
    return Run(done.returncode, done.stdout, done.stderr, calls, lines)


# --- What should happen, worked out here and not by the code under test

def single(x):
    return struct.unpack("<f", struct.pack("<f", x))[0]


def expected(op, n):
    bits = []
    for i in range(n):
        q = (0xFD + 37 * i) % 256
        if op.startswith("signed") and q > 127:
            q -= 256
        x = 2.0 - 0.25 * (i % 32)
        scaled = single(q * 0.5)
        y = single(scaled + x) if op.endswith("add") else single(scaled * x)
        bits.append(struct.unpack("<I", struct.pack("<f", y))[0])
    return "".join(f"{b}\n" for b in bits)


def transcript(name, n):
    """Every call of a good request, with every argument."""
    return [
        "cuInit flags=0",
        "cuDeviceGet ordinal=0",
        "cuDeviceGetAttribute attribute=75 device=0",
        "cuDeviceGetAttribute attribute=76 device=0",
        "cuDeviceGetAttribute attribute=2 device=0",
        "cuCtxCreate_v2 flags=0 device=0",
        "cuModuleLoadData image=set",
        f"cuModuleGetFunction module={MODULE} name={name}",
        f"cuMemAlloc_v2 bytes={n}",
        f"cuMemAlloc_v2 bytes={4 * n}",
        f"cuMemAlloc_v2 bytes={4 * n}",
        f"cuMemcpyHtoD_v2 to={Q} bytes={n}",
        f"cuMemcpyHtoD_v2 to={X} bytes={4 * n}",
        f"cuLaunchKernel function={FUNCTION} grid=1,1,1 block={n},1,1 shared=0 stream=0 extra=0 "
        f"q={Q} scale=0x3f000000 x={X} out={OUT}",
        "cuCtxSynchronize",
        f"cuMemcpyDtoH_v2 from={OUT} bytes={4 * n}",
        f"cuMemcpyDtoH_v2 from={Q} bytes={n}",
        f"cuMemFree_v2 at={OUT}",
        f"cuMemFree_v2 at={X}",
        f"cuMemFree_v2 at={Q}",
        f"cuModuleUnload module={MODULE}",
        f"cuCtxDestroy_v2 context={CONTEXT}",
    ]


def seam_transcript(name):
    """The same for the session: 33 lanes on die 1, each buffer between guards of 256 bytes."""
    q, x = 33 + 512, 4 * 33 + 512
    inside = {at: hex(int(at, 16) + 256) for at in (Q, X, OUT)}
    return [
        "cuInit flags=0",
        "cuDeviceGet ordinal=1",
        "cuDeviceGetAttribute attribute=75 device=1",
        "cuDeviceGetAttribute attribute=76 device=1",
        "cuDeviceGetAttribute attribute=2 device=1",
        "cuDeviceGetAttribute attribute=1 device=1",
        "cuCtxCreate_v2 flags=0 device=1",
        "cuModuleLoadData image=set",
        f"cuModuleGetFunction module={MODULE} name={name}",
        f"cuMemAlloc_v2 bytes={q}",
        f"cuMemAlloc_v2 bytes={x}",
        f"cuMemAlloc_v2 bytes={x}",
        f"cuMemcpyHtoD_v2 to={Q} bytes={q}",
        f"cuMemcpyHtoD_v2 to={X} bytes={x}",
        f"cuMemcpyHtoD_v2 to={OUT} bytes={x}",
        f"cuLaunchKernel function={FUNCTION} grid=1,1,1 block=33,1,1 shared=0 stream=0 extra=0 "
        f"q={inside[Q]} scale=0x3f000000 x={inside[X]} out={inside[OUT]}",
        "cuCtxSynchronize",
        f"cuMemcpyDtoH_v2 from={OUT} bytes={x}",
        f"cuMemcpyDtoH_v2 from={Q} bytes={q}",
        f"cuMemcpyDtoH_v2 from={X} bytes={x}",
        f"cuMemFree_v2 at={OUT}",
        f"cuMemFree_v2 at={X}",
        f"cuMemFree_v2 at={Q}",
        f"cuModuleUnload module={MODULE}",
        f"cuCtxDestroy_v2 context={CONTEXT}",
    ]


CLEAN = "context=0 module=0 memory=0"
TAKE = ("cuCtxCreate_v2", "cuModuleLoadData", "cuMemAlloc_v2")
GIVE = ("cuCtxDestroy_v2", "cuModuleUnload", "cuMemFree_v2")
HAND_BACK = TAKE + ("cuDeviceGet", "cuDeviceGetAttribute", "cuModuleGetFunction")


def entry(call):
    return call.split()[0]


# --- Tests

def abi(names, wanted):
    signatures = runpy.run_path(f"{WORK}/driver/signatures.py")["signatures"]

    def read(paths):
        found = {}
        for path in paths:
            with open(path) as f:
                found.update(signatures(f.read()))
        return found

    with tempfile.TemporaryDirectory(dir=f"{WORK}/tmp") as out:
        blood("build", "--dev", "--emit", "ir", "smoke.main", "-o", f"{out}/ir")
        binding = read(glob.glob(f"{out}/ir/*.ll"))
    for source in ("cuda/launch.c", "fake/fake_cuda.c"):
        sh("clang", "-S", "-emit-llvm", "-O0", "-o", f"{WORK}/tmp/{os.path.basename(source)}.ll", f"{WORK}/driver/{source}")
    binding.update(read([f"{WORK}/tmp/launch.c.ll"]))
    double = read([f"{WORK}/tmp/fake_cuda.c.ll"])
    for name in names:
        types = list(wanted[name])
        check("fake matches cuda.h", double.get(name) == types, f"{name} {double.get(name)}, wanted {types}")
        if name in HANDLES and name != "cuLaunchKernel":
            types[1 + HANDLES[name]] = "i64"
        check("binding matches cuda.h", binding.get(name) == types, f"{name} {binding.get(name)}, wanted {types}")
    extra = set(binding) - set(names)
    check("binding matches cuda.h", not extra, f"other cu* declarations {extra}")


def imports(names, program="smoke"):
    table = sh("nm", "-D", "--undefined-only", f"{WORK}/{program}")
    found = {line.split()[-1] for line in table.splitlines() if re.search(r" (cu[A-Z]|k80_)", line)}
    check("imports", found == set(names) | {LOCK}, f"imports {sorted(found ^ (set(names) | {LOCK}))}")
    dynamic = sh("readelf", "-dW", f"{WORK}/{program}")
    needed = set(re.findall(r"NEEDED.*\[(.*)\]", dynamic))
    check("imports", needed <= NEEDED | {"libcuda.so.1"} and "libcuda.so.1" in needed, f"needs {needed}")
    versions = set(re.findall(r"GLIBC_[A-Z0-9_.]+", sh("readelf", "-VW", f"{WORK}/{program}")))
    print("glibc versions wanted, judged by the separate audit:", *sorted(versions, key=lambda v: (len(v), v)))
    check("imports", "RPATH" not in dynamic and "RUNPATH" not in dynamic, "a built-in library path")


def good(images, names):
    seen = set()
    for path, name, op, foreign in images:
        for n in (1, 33, 1024):
            run = smoke(["/image", name, str(n)], image=path, op=op if foreign else None)
            check("results", run.code == 0 and run.out == expected(op, n) and not run.err,
                  f"{name} n={n} exit {run.code} {run.err.strip()}")
            check("calls and arguments", run.calls == transcript(name, n), f"{name} n={n}\n" + "\n".join(
                f"  got {a}\n  not {b}" for a, b in zip(run.calls, transcript(name, n)) if a != b))
            check("nothing left", run.log and run.log[-1].endswith(CLEAN), f"{name} n={n} {run.log[-1:]}")
            seen |= {entry(c) for c in run.calls}
    for name in names:
        check("entries reached", name in seen, name)


def widths():
    run = smoke(["widths"])
    codes = [1, 0, 101, 0, 1, 0, 2, 0, 1, 1, 400, 0, 0]
    check("full widths", run.code == 0 and run.out == "".join(f"{c}\n" for c in codes),
          f"exit {run.code} {run.out.split()} {run.err.strip()}")
    for line in ("cuInit flags=0x80000001", "cuDeviceGet ordinal=-5", "cuCtxCreate_v2 flags=0x80000004 device=0",
                 "cuMemAlloc_v2 bytes=4294967300", f"cuMemcpyHtoD_v2 to={Q} bytes=5",
                 f"cuMemcpyDtoH_v2 from={Q} bytes=4294967300",
                 "cuLaunchKernel function=0xf00000000000000f grid=2,3,4 block=5,6,2147483655 shared=0 stream=0 "
                 "extra=0 q=0xb scale=0xbe000000 x=0xc out=0xd"):
        check("full widths", line in run.calls, line)


def missing(names, image, program="smoke", good_args=("/image", "dequant", "33"), good_calls=22):
    """The loader must stop the program before a single call, or the library's own start-up code, runs."""
    every = names + OLD + [LOCK]
    for name in names:
        fake(f"without/{name}", [n for n in every if n != name])
        run = smoke(good_args, fake_dir=f"without/{name}", image=image, program=program)
        check("missing symbol", run.code == 127 and not run.out and f"undefined symbol: {name}" in run.err
              and not run.log, f"{name} exit {run.code}, {len(run.calls)} calls, {run.err.strip()}")

    run = smoke(good_args, fake_dir=None, image=image, program=program)
    check("no library", run.code == 127 and not run.out and "libcuda.so.1: cannot open" in run.err,
          f"exit {run.code} {run.err.strip()}")

    # A complete library in the system's folder stands for an installed driver.
    os.makedirs(f"{WORK}/empty", exist_ok=True)
    run = smoke(good_args, fake_dir="empty", image=image, system="fake", program=program)
    check("system library", run.code == 0 and len(run.calls) == good_calls,
          f"control: the loader should have found the system copy, exit {run.code}")
    run = smoke(good_args, fake_dir="without/cuMemAlloc_v2", image=image, system="fake", program=program)
    check("system library", run.code == 127 and not run.log,
          f"a missing symbol was looked up elsewhere, exit {run.code}, {len(run.calls)} calls")
    fake("real", names + OLD)
    for fake_dir in ("real", "empty"):
        run = smoke(good_args, fake_dir=fake_dir, image=image, system="real", program=program)
        check("lock", run.code == 127 and f"undefined symbol: {LOCK}" in run.err and not run.log,
              f"{fake_dir}: started without the fake, exit {run.code}, {len(run.calls)} calls")


def faults(calls, request, reported, waits=False):
    """Fail each call of a good request in turn. `request(fault)` runs it, `reported(run, call, mode, code)`
    says whether the program named the fault. A program that `waits` gives nothing back until
    cuCtxSynchronize has said that the device is done, and nothing at all if that fails."""
    takes = [k for k, call in enumerate(calls) if entry(call) in TAKE]
    first_release = len(calls) - len(takes)  # The last calls give everything back, newest first.
    gives = {k: len(calls) - 1 - i for i, k in enumerate(takes)}
    for k, call in enumerate(calls):
        for mode in ("refuse", "late", "hollow"):
            if mode == "hollow" and entry(call) not in HAND_BACK:
                continue  # Nothing comes back, so only the caller's own checks could notice.
            code = {"refuse": 900 + k, "late": 700 + k, "hollow": 0}[mode]
            run = request(f"{k + 1} {mode} {code}")
            what = f"{mode} at call {k + 1} {entry(call)}"
            check("fault reported", run.code == 3 and reported(run, call, mode, code),
                  f"{what}: exit {run.code} {run.err.strip()!r}")
            check("no output after a fault", run.out == "", f"{what}: {run.out[:40]!r}")
            if mode == "hollow" and entry(call) in ("cuDeviceGet", "cuDeviceGetAttribute"):
                # The caller may make more queries before it judges a number. It may not take anything.
                check("nothing taken on an unread number", not {entry(c) for c in run.calls} & set(TAKE), what)
                continue
            owed = range(k + 1, len(calls)) if k >= first_release else sorted(gives[t] for t in takes if t < k)
            stuck = waits and entry(call) == "cuCtxSynchronize"
            if stuck:
                owed = []
            elif waits and entry(call) == "cuLaunchKernel":
                owed = [k + 1, *owed]
            check("released once, in order", run.calls == calls[:k + 1] + [calls[i] for i in owed],
                  f"{what}: {[entry(c) for c in run.calls[k:]]}")
            # What a failed call may still hold cannot be released, because its handle is not trusted.
            took = k in takes and mode == "late"
            kept = k >= first_release and mode == "refuse" or stuck
            clean = bool(run.log) and run.log[-1].endswith(CLEAN)
            check("leftovers are known", clean != (took or kept), f"{what}: {run.log[-1:]}")


def smoke_faults(image):
    faults(transcript("dequant", 33), lambda fault: smoke(["/image", "dequant", "33"], image=image, fault=fault),
           lambda run, call, mode, code: run.err == f"fault {-2 if mode == 'hollow' else code}\n")


def plans(image):
    """The fake must refuse a fault plan it cannot read, and hold a program that is told to hang."""
    request = lambda fault: smoke(["/image", "dequant", "33"], image=image, fault=fault, patience=1)
    for plan in ("1", "1 late", "1 late 5x", "0 refuse 1", "1 oops 5", "1 refuse 0", "1 refuse 5;", "1 refuse 5;1 late 6",
                 ";".join(f"{k} refuse 5" for k in range(1, 34))):
        run = request(plan)
        check("bad fault plan", run.code == 98 and not run.log and not run.out, f"{plan[:40]!r}: exit {run.code}, {len(run.calls)} calls")
    run = request(";".join(f"{k} hollow 0" for k in range(2, 33)) + ";1 refuse 5")
    check("fault plan", run.code == 3 and run.err == "fault 5\n", f"32 faults: exit {run.code} {run.err.strip()!r}")
    run = request("15 hang 0")
    check("fault plan", run.code == "timeout" and run.log[-1:] == ["cuCtxSynchronize"], f"hang: exit {run.code} {run.log[-1:]}")


def seam(names, images):
    """The session in runtime/, over the binding, against the fake library."""
    with open(f"{WORK}/launch/session.blood", "rb") as f:
        print("runtime/session.blood", hashlib.sha256(f.read()).hexdigest())
    write(f"{WORK}/driver/workspace.blood", 'Workspace { members: ["cuda", "launch"] }\n')
    os.rename(f"{WORK}/launch", f"{WORK}/driver/launch")
    blood("check")
    blood("build", "--release" if RELEASE else "--dev", "launch.main", "-o", f"{WORK}/seam")

    def request(fault=None, number=0, again=()):
        path, name, op, foreign = images[number]
        return smoke(["/image", name, *again], image=path, op=op if foreign else None, fault=fault, program="seam")

    for number, (_, name, op, _) in enumerate(images):
        run = request(number=number)
        check("results", run.code == 0 and run.out == expected(op, 33) and not run.err,
              f"{name} exit {run.code} {run.err.strip()}")
        check("nothing left", bool(run.log) and run.log[-1].endswith(CLEAN), f"{name} {run.log[-1:]}")
        check("calls and arguments", run.calls == seam_transcript(name), f"{name}\n" + "\n".join(
            f"  got {a}\n  not {b}" for a, b in zip(run.calls, seam_transcript(name)) if a != b))
    imports(names, "seam")
    missing(names, images[0][0], "seam", ("/image", "dequant"), 25)
    calls = seam_transcript(images[0][1])
    print("\n".join(calls))
    for name in names:
        check("entries reached", name in map(entry, calls), name)

    def ends(call, code):
        """An uncertain resource or a CUresult which requires a new process."""
        return (entry(call) in (*GIVE, *TAKE, "cuCtxSynchronize")
                or code in {700, 702, 714, 715, 716, 717, 718, 719, 911})

    def reported(run, call, mode, code):
        named = mode == "hollow" or re.search(rf"\b{code}\b", run.err.split("cleanup=")[0])
        left = 5 if entry(call) == "cuCtxSynchronize" else 0  # not given back
        return named and f" cleanup={left} quarantined={str(ends(call, code)).lower()}\n" in run.err

    faults(calls, request, reported, waits=True)

    shut = "Trouble { step: Step.Check, cause: Cause.Refused { 0: this process is quarantined } } cleanup=0 quarantined=true"
    for k, mode in ((7, "hollow"), (8, "hollow"), (10, "hollow"), (21, "refuse"), (23, "late"), (24, "refuse"), (25, "refuse"),
                    (7, "refuse"), (16, "refuse"), (17, "refuse")):
        fault = f"{k} {mode} {0 if mode == 'hollow' else 300}"
        once, run = request(fault), request(fault, again=["again"])
        if ends(calls[k - 1], 0 if mode == "hollow" else 300):
            check("no second request", run.calls == once.calls and run.err.splitlines()[-1:] == [shut] and not run.out,
                  f"{fault}: {len(run.calls) - len(once.calls)} more calls, {run.err.strip()!r}")
        else:
            # The fake gives the second one other addresses.
            check("second request", run.code == 0 and run.out == expected(images[0][2], 33)
                  and [*map(entry, run.calls)] == [*map(entry, once.calls + calls)],
                  f"{fault}: exit {run.code} {run.err.strip()!r}")
    for fault in ("13 refuse 719", "16 refuse 719", "18 refuse 719", "18 late 700", "2 late 702", "14 late 911"):
        once, run = request(fault), request(fault, again=["again"])
        check("fatal status stops reuse", run.calls == once.calls and run.err.splitlines()[-1:] == [shut]
              and not run.out and run.code != 0, f"{fault}: {run.code} {run.err.strip()!r}")
    run = request("8 refuse -1")
    check("fault reported", "Cause.Driver { 0: 999 }" in run.err, f"a negative status: {run.err.strip()!r}")
    run = request("18 late 718;20 refuse 400;23 refuse 201")
    check("several faults", run.code == 3 and not run.out and run.calls == calls[:18] + calls[20:] and run.err.splitlines() == [
        "Trouble { step: Step.CopyOut { 0: Role.Out }, cause: Cause.Driver { 0: 718 } } cleanup=2 quarantined=true",
        "Trouble { step: Step.Free { 0: Role.X }, cause: Cause.Driver { 0: 400 } }",
        "Trouble { step: Step.Destroy, cause: Cause.Driver { 0: 201 } }"], f"exit {run.code} {run.err.strip()!r}")
    run = request("16 late 716;17 refuse 917")
    check("several faults", run.code == 3 and not run.out and run.calls == calls[:17] and run.err.splitlines() == [
        "Trouble { step: Step.Launch, cause: Cause.Driver { 0: 716 } } cleanup=6 quarantined=true",
        "Trouble { step: Step.Sync, cause: Cause.Driver { 0: 917 } }",
        *(f"Trouble {{ step: Step.{step}, cause: Cause.Refused {{ 0: not released, the device may still be using it }} }}"
          for step in ("Free { 0: Role.Out }", "Free { 0: Role.X }", "Free { 0: Role.Q }", "Unload", "Destroy"))],
          f"exit {run.code} {run.err.strip()!r}")
    for fault in ("16 refuse 1", "17 refuse 719", "10 hollow 0", "24 refuse 400"):
        print(f"{fault}: {request(fault).err.strip()}")


def finish():
    failed = sum(total - passed for passed, total in tally.values())
    for group, (passed, total) in tally.items():
        print(f"{passed:4}/{total:<4} {group}")
    print(f"{'FAIL' if failed else 'PASS'} {'session seam' if '--seam' in sys.argv else 'driver ABI'}, fake library only "
          f"({'release' if RELEASE else 'dev'} build, {sum(t for _, t in tally.values()) - failed} checks passed, {failed} failed)")
    return 1 if failed else 0


def images_refused(image):
    with open(image, "rb") as f:
        whole = f.read()
    for name, data in {"empty": b"", "cut short": whole[:1000], "one byte short": whole[:-1],
                       "PTX text": b".version 7.4\n.target sm_37\n" + b" " * 100,
                       "code past the end": whole.replace(struct.pack("<QQ", 0x4c0, 0xc0),  # where .text.dequant is
                                                          struct.pack("<QQ", 0x4c0, len(whole)))}.items():
        path = f"{WORK}/tmp/bad.cubin"
        with open(path, "wb") as f:
            f.write(data)
        run = smoke(["/image", "dequant", "33"], image=path)
        check("bad image not sent", run.code == 3 and run.err == "fault -1\n" and not run.out
              and "cuModuleLoadData image=set" not in run.calls and run.log[-1].endswith(CLEAN),
              f"{name}: exit {run.code} {run.err.strip()!r}")
    run = smoke(["/image", "absent", "33"], image=image, op="signed-mul")
    check("unknown entry", run.code == 3 and run.err == "fault 500\n" and not run.out,
          f"exit {run.code} {run.err.strip()!r}")


# --- Deliberate mistakes. Each must be noticed by the group of checks named beside it.

CUDA, LAUNCH, SMOKE = "cuda/cuda.blood", "cuda/launch.c", "smoke/smoke.blood"
MUTANTS = [
    ("a 32-bit module handle", "binding matches cuda.h", CUDA,
     [("fn unload_module(module: u64) -> i32", "fn unload_module(module: u32) -> i32"),
      ("Api.unload_module(module)", "Api.unload_module((module & 0xffffffff).to_u32())")]),
    ("a 64-bit attribute number", "binding matches cuda.h", CUDA,
     [("attribute: i32, device: i32) -> i32 =", "attribute: i64, device: i32) -> i32 ="),
      ("Api.attribute(mut value, attribute, device)", "Api.attribute(mut value, attribute.to_i64(), device)")]),
    ("cuMemAlloc without _v2", "link", CUDA, [('"cuMemAlloc_v2"', '"cuMemAlloc"')]),
    ("x and out swapped", "calls and arguments", LAUNCH, [("&cells.x, &cells.out", "&cells.out, &cells.x")]),
    ("the packed 32 bytes as the pointer array", "results", LAUNCH,
     [("void *params[] = {&cells.q, &cells.scale, &cells.x, &cells.out};", "void **params = (void **)&cells;")]),
    ("the cells passed as extra", "results", LAUNCH, [("0, NULL, params, NULL", "0, NULL, NULL, params")]),
    ("block before grid", "calls and arguments", CUDA,
     [("grid[0], grid[1], grid[2],\n        block[0], block[1], block[2],",
       "block[0], block[1], block[2],\n        grid[0], grid[1], grid[2],")]),
    ("synchronize never called", "results", CUDA, [("check(Api.synchronize())?", "check(0)?")]),
    ("result codes ignored", "fault reported", CUDA, [("if code != 0 {", "if code < 0 {")]),
    ("a short read", "calls and arguments", CUDA, [("from_u64(to.len())", "from_u64(to.len() - 1)")]),
    ("any bytes accepted as an image", "bad image not sent", CUDA, [("if !is_whole_elf(image)", "if false")]),
    ("the smoke program without its lock", "lock", SMOKE, [("        if Lock.fake() != 1 { return 4 }\n", "")]),
]


def mutants(names, wanted, images):
    image = images[0][0]
    runners = {"binding matches cuda.h": lambda: abi(names, wanted), "results": lambda: good(images[:1], names),
               "calls and arguments": lambda: good(images[:1], names), "fault reported": lambda: smoke_faults(image),
               "bad image not sent": lambda: images_refused(image), "lock": lambda: missing(names, image),
               "missing symbol": lambda: missing(names, image)}
    survivors = 0

    def verdict(name, group):
        tally.clear()
        with open(os.devnull, "w") as quiet:
            sys.stdout, screen = quiet, sys.stdout
            try:
                runners[group]()
            finally:
                sys.stdout = screen
        passed, total = tally[group]
        others = [g for g, (p, t) in tally.items() if p < t and g != group]
        print(f"{'caught' if passed < total else 'SURVIVED'}  {name}: {group} {passed}/{total}"
              + (f", also {', '.join(others)}" if others else ""), flush=True)
        return passed == total

    def isolated_build(ok=True):
        return blood("build", "--dev", "smoke.main", "-o", f"{WORK}/smoke", ok=ok)

    for name, group, file, changes in MUTANTS:
        path = f"{WORK}/driver/{file}"
        with open(path) as f:
            original = text = f.read()
        for old, new in changes:
            if text.count(old) != 1:
                sys.exit(f"{name}: {old!r} is there {text.count(old)} times")
            text = text.replace(old, new)
        write(path, text)
        if group == "link":
            manifest = f"{WORK}/driver/cuda/package.blood"
            with open(manifest) as f:
                symbols = f.read()
            write(manifest, symbols.replace('"cuMemAlloc_v2"', '"cuMemAlloc"'))
            done = isolated_build(ok=False)
            write(manifest, symbols)
            caught = done.returncode and "undefined symbol: cuMemAlloc\n" in done.stdout
            print(f"{'caught' if caught else 'SURVIVED'}  {name}: the link stub has no such symbol", flush=True)
            survivors += not caught
        else:
            try:
                isolated_build()
                survivors += verdict(name, group)
            finally:  # one of these programs has no lock
                if os.path.exists(f"{WORK}/smoke"): os.remove(f"{WORK}/smoke")
        write(path, original)

    # The same sources, linked so that symbols are looked up at their first call.
    os.environ["BLOOD_CC"] = write(f"{WORK}/tmp/lazy", "#!/bin/bash\n"
                                   'exec /usr/bin/clang "${@/-Wl,-z,relro,-z,now/-Wl,-z,lazy}"\n')
    os.chmod(os.environ["BLOOD_CC"], 0o700)
    isolated_build()
    survivors += verdict("symbols bound lazily", "missing symbol")
    run = smoke(["/image", "dequant", "33"], fake_dir="without/cuLaunchKernel", image=image)
    print(f"        without cuLaunchKernel it made {len(run.calls)} calls, then exit {run.code}, {run.log[-1:]}")
    print(f"{'FAIL' if survivors else 'PASS'} {len(MUTANTS) + 1} mistakes, {survivors} not noticed")
    return 1 if survivors else 0


def main():
    isolation()
    with open(f"{WORK}/stub-symbols.txt") as f:
        names = sorted(line.split()[-1] for line in f if line.strip())
    with open(f"{WORK}/driver/abi.txt") as f:
        wanted = {w[0]: w[1:] for w in (line.split() for line in f if not line.startswith("#"))}
    check("symbol list", len(names) == 14 and sorted(wanted) == names, "abi.txt and stub-symbols.txt differ")

    stopped = blood("build", "--dev", "smoke.main", "-o", f"{WORK}/smoke", ok=False)
    check("no stub, no link", stopped.returncode != 0 and "k80_cuda_link" in stopped.stdout, stopped.stdout[-300:])
    link_stub(names + [LOCK])
    sh("clang", "-c", "-fPIC", "-O1", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror", "-Wno-unused-value",
       "-o", f"{WORK}/tmp/fake.o", f"{WORK}/driver/fake/fake_cuda.c")
    fake("fake", names + OLD + [LOCK])

    blood("check")
    print("lint", blood("lint").strip())
    print(blood("test", "--engine", "vm", "-k", "elf bounds").strip().splitlines()[-1])
    images = cubins()
    if "--mutants" in sys.argv:
        return mutants(names, wanted, images)
    if "--seam" in sys.argv:
        seam(names, images)
        return finish()

    blood("build", "--release" if RELEASE else "--dev", "smoke.main", "-o", f"{WORK}/smoke")
    abi(names, wanted)
    imports(names)
    good(images, names)
    widths()
    missing(names, images[0][0])
    smoke_faults(images[0][0])
    images_refused(images[0][0])
    plans(images[0][0])

    return finish()


if __name__ == "__main__":
    sys.exit(main())
