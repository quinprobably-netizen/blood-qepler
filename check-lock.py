#!/usr/bin/env python3
"""Static check: look for a launcher in this tree that could be built or loaded without the fake-driver lock.

  python3 -IB check-lock.py            # inspect this repository; exit 1 on any violation
  python3 -IB check-lock.py --selftest # plant mistakes in temporary copies and confirm every one is caught

Builds nothing. Checks three invariants across the whole tree:
1. Every Blood program root (`pub fn main`) whose package or dependency chain can reach any `cu[A-Z]*`
   driver symbol declares and calls `k80_fake_driver` itself, or is listed below with the library that
   does it for it. The one exception is the widths-check fixture in `experiments/q8bind/link/main.blood`. Only
   `widths()` in its `steps.sh` may build it: under a library name that nothing provides, and removed right after
   `nm` and on exit. No package links a library named `cuda`. Two tests build programs without the lock that do ask
   for the driver by its real name, `binaries()` in `experiments/swapbind/judge.py` and one mutant of
   `driver/check.py`. Each has to remove them right after use.
2. Every script (by suffix, shebang or Makefile name) mentioning `libcuda`, `-lcuda`, or `k80_cuda_link`
   is on the explicit allowlist below with its reason. The names a sandbox looks for to hide them don't count.
3. Every Python script using `ctypes` is on the explicit allowlist below, no shell script uses it, and the
   one that loads a CUDA library does so once, in `raw()`, which checks `k80_fake_driver` first.

It reads text only. It catches mistakes, not somebody who sets out to get round it.
"""
import os, re, shutil, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# The single Blood program root allowed to reach cu* without k80_fake_driver: built only to inspect its imports and
# the widths of its C functions, under a library name that nothing provides, and deleted again by q8bind/steps.sh.
ALLOWED_UNLOCKED_ROOTS = {
    "experiments/q8bind/link/main.blood": "ABI width and import check only; built by widths() in steps.sh, which can't leave a loadable program",
}

# What widths() in q8bind/steps.sh has to do, in this order.
WIDTHS_BUILD = (
    "-Wl,-soname,libk80_widths_only.so -o driver/cuda/link/libk80_cuda_link.so",
    'trap "rm -f $(printf %q "$kept/program")" EXIT',
    'blood build $mode q8link.main -o "$1/program"',
    'rm -f "$1/program"',
)

# What binaries() in swapbind/judge.py has to do with what it builds, in this order: never executable, and removed.
JUDGE_BUILD = (
    'capture_output=True, timeout=20, umask=0o111)',
    "yield folder / name",
    "finally:",
    "shutil.rmtree(folder)",
)

# And driver/check.py with the program of each mutant, one of which has the lock taken out.
CHECK_REMOVES = (
    "                survivors += verdict(name, group)\n"
    "            finally:  # one of these programs has no lock\n"
    '                if os.path.exists(f"{WORK}/smoke"): os.remove(f"{WORK}/smoke")\n'
)

# Roots whose lock sits in a library they depend on, and why that is enough.
LOCKED_BY_LIBRARY = {
    "experiments/swapbind/worker/main.blood": "every request goes through swapbind.run, which asks the fake first",
}

# Every script in the tree that names libcuda, -lcuda, or k80_cuda_link for more than hiding it, and why.
LIBCUDA_SCRIPTS = {
    "check-lock.py": "this audit script itself",
    "driver/adapter/cc.sh": "portable glibc-2.16 C compiler adapter linking against stub -lk80_cuda_link",
    "driver/check.py": "builds fake libcuda.so.1 and tests locked driver/smoke and driver/seam",
    "driver/check.sh": "runs driver/check.py inside runtime/box.sh",
    "experiments/compiler_check/box_changes.sh": "mutation test for box.sh host-driver masking",
    "experiments/pairq8/build.sh": "builds fake libcuda.so.1 and locked q8worker inside bwrap",
    "experiments/pairrun/build.sh": "builds fake libcuda.so.1, unlocked negative-control stub, and locked worker inside bwrap",
    "experiments/pairrun/drill.py": "passes fake libcuda directory in LD_LIBRARY_PATH to locked worker",
    "experiments/pairrun/parent.py": "passes fake libcuda directory in LD_LIBRARY_PATH to locked worker",
    "experiments/q8bind/faults.sh": "runs locked q8worker against fake libcuda.so.1",
    "experiments/q8bind/steps.sh": "builds fake libcuda.so.1, tests locked q8worker, runs the widths check",
    "experiments/q8bind/two.sh": "runs two locked q8workers against fake libcuda.so.1",
    "experiments/swapbind/binary.py": "checks ELF imports of locked swapbind binaries against libcuda.so.1",
    "experiments/swapbind/judge.py": "runs locked swapbind worker/probe and --raw (which checks k80_fake_driver before ctypes.CDLL)",
    "experiments/swapbind/steps.sh": "builds fake/strict libcuda.so.1 and tests locked swapbind worker/probe",
    "runtime/check.sh": "runs runtime tests inside runtime/box.sh",
    "validation/dispatch/occupancy.sh": "compiles CUDA occupancy header in podman without linking libcuda",
}

# Every Python file that imports ctypes, and whether it touches CUDA driver calls.
CTYPES_FILES = {
    "experiments/pairq8/test/drill.py": (False, "libc prctl(PR_SET_CHILD_SUBREAPER) only"),
    "experiments/pairrun/parent.py": (False, "libc prctl(PR_SET_PDEATHSIG/SUBREAPER) only"),
    "experiments/q8_fused/compare_arithmetic.py": (False, "libm.so.6 only"),
    "experiments/swapbind/judge.py": (True, "loads fake/strict libcuda.so.1 in --raw after verifying k80_fake_driver"),
    "supervision/drill.py": (False, "libc prctl(PR_SET_PDEATHSIG) only"),
    "supervision/guard.py": (False, "libc prctl / mount only"),
}

SAFE_NONCUDA_CDLL = re.compile(r'\bCDLL\(\s*(?:None(?:\s*,\s*use_errno=True)?|"libm\.so\.6")\s*\)')
ANY_CDLL_CALL = re.compile(r'\b(?:CDLL|LoadLibrary)\s*\([^)]*\)')

CU_RE = re.compile(r'"(cu[A-Z][A-Za-z0-9_]*)"|\bcu[A-Z][A-Za-z0-9_]*\s*\(')
LOCK_RE = re.compile(r"\bk80_fake_driver\b")
BLOOD_LOCK_RE = re.compile(r'\bfn\s+(\w+)\s*\([^)]*\)[^\n]*=\s*"k80_fake_driver"')
MAIN_RE = re.compile(r"\bpub\s+fn\s+main\b")
LIBCUDA_RE = re.compile(r"libcuda|-l\s*:?cuda\b|k80_cuda_link")
# What a mask writes: the names it looks for so as to hide them. Naming a file to hide it neither links nor loads it.
MASK_RE = re.compile(r"""-i?name '[^'\n]*'|startswith\(\("libcuda", "libnvidia"[^)]*\)\)""")
CTYPES_RE = re.compile(r"\b(?:_?ctypes|cffi)\b")
CDLL_RE = re.compile(r"\b(?:CDLL|cdll|LoadLibrary)\b")


def calls_lock(text):
    """Whether this Blood source declares k80_fake_driver and calls it, so that the symbol is imported."""
    code = re.sub(r"(?m)//.*$", "", text)
    return any(re.search(r"\." + re.escape(name) + r"\(\)", code) for name in BLOOD_LOCK_RE.findall(code))


def scripts(top):
    """Every shell or Python script and Makefile: (path, relative name, "sh" | "py" | "make", text)."""
    for path in sorted(top.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(errors="ignore")
        first = text.split("\n", 1)[0]
        if path.suffix == ".py" or (first.startswith("#!") and "python" in first):
            kind = "py"
        elif path.suffix == ".sh" or first.startswith("#!"):
            kind = "sh"
        elif path.name in ("Makefile", "makefile") or path.suffix == ".mk":
            kind = "make"
        else:
            continue
        yield path, path.relative_to(top).as_posix(), kind, text


def package_deps(top, pkg_dir):
    """Return local non-test dependency package paths (relative to top) from deps: [...] in package.blood."""
    pkg = pkg_dir / "package.blood"
    if not pkg.is_file():
        return []
    text = pkg.read_text()
    m_deps = re.search(r"(?<!test_)deps:\s*\[([^\]]*)\]", text, re.S)
    if not m_deps:
        return []
    out = []
    for m in re.finditer(r'path:\s*"([^"]+)"', m_deps[1]):
        target = (pkg_dir / m[1]).resolve()
        if target.is_relative_to(top.resolve()):
            out.append(target.relative_to(top.resolve()).as_posix())
    return out


def pkg_facts(top, pkg_rel):
    """Return (has_cu, has_lock) from .blood files and linked c_sources inside pkg_rel. A program root's own lock
    doesn't count for the package: it says nothing about the other programs that are built from it."""
    pkg_dir = top / pkg_rel
    if not pkg_dir.is_dir():
        return False, False
    has_cu = has_lock = False
    pkg_file = pkg_dir / "package.blood"
    linked_c = set()
    if pkg_file.is_file():
        pt = pkg_file.read_text(errors="ignore")
        m_deps = re.search(r"(?<!test_)deps:\s*\[([^\]]*)\]", pt, re.S)
        if m_deps and re.search(r'Dep\s*\{[^}]*name:\s*"cuda"', m_deps[1]):
            has_cu = True
        for mc in re.finditer(r"c_sources:\s*\[([^\]]*)\]", pt, re.S):
            linked_c.update(re.findall(r'"([^"]+)"', mc[1]))
    for f in sorted(pkg_dir.iterdir()):
        if not f.is_file() or f.name == "package.blood":
            continue
        if f.suffix == ".blood":
            t = f.read_text(errors="ignore")
            if CU_RE.search(t) or re.search(r"\bDriver\.Native\b|\bcuda\.Api\b", t):
                has_cu = True
            if not f.name.endswith("_tests.blood") and not MAIN_RE.search(t) and calls_lock(t):
                has_lock = True
        elif f.suffix in (".c", ".h") and (not pkg_file.is_file() or f.name in linked_c):
            t = f.read_text(errors="ignore")
            if CU_RE.search(t):
                has_cu = True
    return has_cu, has_lock


def audit(top):
    top = top.resolve()
    errors = []

    # 1. Blood program roots and package dependency reachability.
    packages = {p.parent.relative_to(top).as_posix() for p in top.rglob("package.blood")}
    deps_map = {pkg: package_deps(top, top / pkg) for pkg in packages}
    facts_map = {pkg: pkg_facts(top, pkg) for pkg in packages}

    def reachable(start):
        seen, stack = set(), [start]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for d in deps_map.get(cur, ()):
                stack.append(d)
        return sorted(seen)

    for blood in sorted(top.rglob("*.blood")):
        text = blood.read_text(errors="ignore")
        if not MAIN_RE.search(text):
            continue
        rel = blood.relative_to(top).as_posix()
        pkg = blood.parent.relative_to(top).as_posix()
        chain = reachable(pkg) if pkg in packages else [pkg]
        facts = [facts_map[p] if p in facts_map else pkg_facts(top, p) for p in chain]
        can_reach_cu = any(f[0] for f in facts)
        locked = calls_lock(text) or (rel in LOCKED_BY_LIBRARY and any(f[1] for f in facts))
        if can_reach_cu and not locked:
            if rel not in ALLOWED_UNLOCKED_ROOTS:
                errors.append(f"unlocked program root reaches cu* without k80_fake_driver: {rel}")

    for pkg_file in sorted(top.rglob("package.blood")):
        for libs in re.findall(r"libs:\s*\[([^\]]*)\]", pkg_file.read_text(errors="ignore")):
            if re.search(r'"(?::?libcuda[^"]*|cuda)"', libs):
                errors.append(f"package links the driver itself: {pkg_file.relative_to(top).as_posix()}")

    # The unlocked root is built in one place, and what that leaves can neither load a driver nor stay.
    q8_steps = top / "experiments/q8bind/steps.sh"
    if q8_steps.is_file():
        st = q8_steps.read_text()
        body = re.search(r"(?ms)^widths\(\) \{.*?^\}", st)
        at = [body[0].find(line) if body else -1 for line in WIDTHS_BUILD]
        if -1 in at or at != sorted(at) or st.count("q8link.main") != 1:
            errors.append("experiments/q8bind/steps.sh can leave an unlocked widths/program that loads the driver")
    else:
        errors.append("experiments/q8bind/steps.sh is missing")
    # The other two places that build a program without the lock: what they build may not outlive its use.
    judge = top / "experiments/swapbind/judge.py"
    jt = judge.read_text() if judge.is_file() else ""
    body = re.search(r"(?ms)^    def built\(.*?(?=^    for why)", jt)
    at = [body[0].find(line) if body else -1 for line in JUDGE_BUILD]
    soname = "-Wl,-soname,libcuda.so.1"
    if -1 in at or at != sorted(at) or jt.count(soname) != 1 or soname not in body[0]:
        errors.append("experiments/swapbind/judge.py can leave an unlocked program that loads the driver")
    check = top / "driver/check.py"
    if not check.is_file() or CHECK_REMOVES not in check.read_text():
        errors.append("driver/check.py can leave its smoke program without the lock")

    for path, rel, kind, text in scripts(top):
        if "q8link" in text and rel not in ("check-lock.py", "experiments/q8bind/steps.sh"):
            errors.append(f"another script builds or names the unlocked program: {rel}")

    # 2. Every script mentioning libcuda / -lcuda / k80_cuda_link must be on LIBCUDA_SCRIPTS.
    for path, rel, kind, text in scripts(top):
        if LIBCUDA_RE.search(MASK_RE.sub("", text)) and rel not in LIBCUDA_SCRIPTS:
            errors.append(f"unlisted script mentions libcuda/-lcuda/k80_cuda_link: {rel}")

    # 3. ctypes: listed Python files only, and the one CUDA loader is guarded.
    for path, rel, kind, text in scripts(top):
        if rel == "check-lock.py" or not CTYPES_RE.search(text):
            continue
        if kind != "py":
            errors.append(f"shell script or Makefile uses ctypes: {rel}")
            continue
        if rel not in CTYPES_FILES:
            errors.append(f"unlisted Python file uses ctypes: {rel}")
            continue
        loads_cuda, _ = CTYPES_FILES[rel]
        if loads_cuda:
            if not guarded_raw(text):
                errors.append(f"ctypes CUDA loader lacks k80_fake_driver guard before CDLL: {rel}")
        else:
            if re.search(r"\bcdll\b|\bLoadLibrary\b", text):
                errors.append(f"non-CUDA ctypes file uses cdll/LoadLibrary: {rel}")
            for m in ANY_CDLL_CALL.finditer(text):
                if not SAFE_NONCUDA_CDLL.fullmatch(m.group(0)):
                    errors.append(f"non-CUDA ctypes file loads unexpected library ({m.group(0)}): {rel}")

    return errors


def guarded_raw(text):
    """The only library load is in raw(): the file is refused by its symbols first, and asked before any cu call."""
    code = "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))
    found = re.search(r"(?ms)^def raw\(.*?(?=^(?:def |class |if )|\Z)", code)
    if not found:
        return False
    body, outside = found[0], code[:found.start()] + code[found.end():]
    loads = list(CDLL_RE.finditer(body))
    refusal = re.search(r"k80_fake_driver\$.*\n?.*raise SystemExit", body)
    asked, first_call = body.find("lib.k80_fake_driver()"), body.find("lib.cu")
    return (not CDLL_RE.search(outside) and len(loads) == 1 and refusal is not None
            and refusal.start() < loads[0].start() < asked < first_call)


def selftest():
    base = Path.home() / ".cache/tmp"
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix="k80-lock-selftest.") as tmp:
        clean = Path(tmp) / "clean"
        shutil.copytree(ROOT, clean, ignore=shutil.ignore_patterns(".blood", "__pycache__", ".git"))
        got = audit(clean)
        if got:
            print("BAD clean tree failed:", *got, sep="\n  ")
            return 1

        def plant(label, mutate, expect):
            copy = Path(tmp) / re.sub(r"[^a-z0-9]+", "-", label.lower())
            shutil.copytree(clean, copy)
            mutate(copy)
            errs = audit(copy)
            if not any(expect in e for e in errs):
                print(f"BAD planted mistake missed ({label}): expected {expect!r}, got {errs}")
                return 1
            return 0

        bad = 0
        # 1. Restore the removed unlocked pointwise launcher.
        def put_pointwise_back(c):
            d = c / "driver/pointwise"
            d.mkdir(parents=True, exist_ok=True)
            (d / "package.blood").write_text('Package { name: "pointwise", version: "0.1.0", deps: [Dep { name: "cuda", source: .Path { path: "../cuda" } }] }\n')
            (d / "main.blood").write_text('namespace pointwise\npub fn main() -> u8 { provide { cuda.Api, Driver.Native } { 0 } }\n')
        bad += plant("restored unlocked pointwise launcher", put_pointwise_back, "driver/pointwise/main.blood")

        # 2. Remove k80_fake_driver from an existing locked worker.
        def unlock_q8worker(c):
            p = c / "experiments/q8bind/worker/main.blood"
            p.write_text(p.read_text().replace("k80_fake_driver", "removed_lock"))
        bad += plant("unlocked q8bind worker", unlock_q8worker, "experiments/q8bind/worker/main.blood")

        # 3. Delete the unlocked program only after widths() has returned, so that `--widths` leaves it.
        def keep_widths_program(c):
            p = c / "experiments/q8bind/steps.sh"
            p.write_text(p.read_text().replace('  rm -f "$1/program"\n', "").replace("diff names widths/imports\n", "rm -f widths/program\ndiff names widths/imports\n"))
        bad += plant("widths/program kept by --widths", keep_widths_program, "widths/program")

        # 4. Add an unlisted script linking against -lcuda / libcuda.so.1.
        def unlisted_script(c):
            (c / "driver/sneaky.sh").write_text("#!/usr/bin/env bash\nclang foo.c -lcuda -o foo\n")
        bad += plant("unlisted script linking -lcuda", unlisted_script, "driver/sneaky.sh")

        # 5. Remove k80_fake_driver guard from swapbind/judge.py raw().
        def unlock_judge_raw(c):
            p = c / "experiments/swapbind/judge.py"
            t = p.read_text()
            i = t.index("def raw(")
            p.write_text(t[:i] + t[i:i + 450].replace("k80_fake_driver", "removed_lock") + t[i + 450:])
        bad += plant("unlocked swapbind/judge.py --raw", unlock_judge_raw, "experiments/swapbind/judge.py")

        # 6. Add a new Python script calling ctypes.CDLL + cuInit without lock.
        def sneaky_ctypes(c):
            (c / "driver/raw_call.py").write_text('import ctypes\nlib = ctypes.CDLL("libcuda.so.1")\nlib.cuInit(0)\n')
        bad += plant("unlisted ctypes CUDA loader", sneaky_ctypes, "driver/raw_call.py")

        # 7. Make an allowlisted non-CUDA ctypes file load another shared library.
        def hijack_noncuda_ctypes(c):
            p = c / "experiments/pairq8/test/drill.py"
            p.write_text(p.read_text() + '\nctypes.CDLL("libcuda.so.1")\n')
        bad += plant("allowlisted non-CUDA ctypes loads libcuda", hijack_noncuda_ctypes, "experiments/pairq8/test/drill.py")

        # 8. A second program in a package whose own program holds the lock.
        def second_root(c):
            (c / "driver/smoke/second.blood").write_text('namespace second\npub fn main() -> u8 { provide { cuda.Api } { let _r = cuda.init() catch { cuda.Refused { code } => return 1 }\n 0 } }\n')
        bad += plant("second program in a locked package", second_root, "driver/smoke/second.blood")

        # 9. Keep the declaration of the lock but never call it.
        def uncalled_lock(c):
            p = c / "experiments/q8bind/worker/main.blood"
            p.write_text(p.read_text().replace("Lock.fake() != 1", "false"))
        bad += plant("lock declared and never called", uncalled_lock, "experiments/q8bind/worker/main.blood")

        # 10. A second library load beside the guarded one.
        def second_load(c):
            p = c / "experiments/swapbind/judge.py"
            p.write_text(p.read_text() + "\n\ndef other(library):\n    lib = ctypes.CDLL(library)\n    lib.cuInit(0)\n")
        bad += plant("second ctypes load in judge.py", second_load, "experiments/swapbind/judge.py")

        # 11. Link the driver that is installed.
        def link_driver(c):
            p = c / "driver/cuda/package.blood"
            p.write_text(p.read_text().replace('"k80_cuda_link"', '"cuda"'))
        bad += plant("package linking libcuda", link_driver, "driver/cuda/package.blood")

        # 12. A script without a suffix.
        def no_suffix(c):
            (c / "driver/build-live").write_text("#!/bin/sh\nclang a.o -lcuda\n")
        bad += plant("script without suffix linking -lcuda", no_suffix, "driver/build-live")

        # 13. ctypes from a shell script.
        def shell_ctypes(c):
            p = c / "sm37/check.sh"
            p.write_text(p.read_text() + "\npython3 -c 'import ctypes; ctypes.CDLL(None).cuInit(0)'\n")
        bad += plant("ctypes in a shell script", shell_ctypes, "sm37/check.sh")

        # 14. Link the unlocked program under the driver's own name.
        def real_name(c):
            p = c / "experiments/q8bind/steps.sh"
            p.write_text(p.read_text().replace("-soname,libk80_widths_only.so", "-soname,libcuda.so.1"))
        bad += plant("unlocked program that loads libcuda", real_name, "widths/program")

        # 15. Leave the unlocked program when the build or the import check fails.
        def no_trap(c):
            p = c / "experiments/q8bind/steps.sh"
            p.write_text(p.read_text().replace('  trap "rm -f $(printf %q "$kept/program")" EXIT\n', ""))
        bad += plant("widths/program kept after a failure", no_trap, "widths/program")

        # 16. Keep the C programs that swapbind/judge.py builds.
        def keep_judged(c):
            p = c / "experiments/swapbind/judge.py"
            p.write_text(p.read_text().replace("            shutil.rmtree(folder)\n", "            pass\n"))
        bad += plant("judge.py keeps its unlocked programs", keep_judged, "experiments/swapbind/judge.py can leave")

        # 17. Keep the smoke program that driver/check.py builds without its lock.
        def keep_smoke(c):
            p = c / "driver/check.py"
            p.write_text(p.read_text().replace('os.remove(f"{WORK}/smoke")', "pass"))
        bad += plant("check.py keeps its unlocked smoke program", keep_smoke, "driver/check.py can leave")

        print(f"17 planted lock-bypass mistakes tested, {bad} missed")
        return 1 if bad else 0


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    if sys.argv[1:]:
        print("usage: check-lock.py [--selftest]", file=sys.stderr)
        return 64
    errors = audit(ROOT)
    for e in errors:
        print(f"FAIL {e}")
    print(f"lock audit: {len(errors)} problems ({len(LIBCUDA_SCRIPTS)} allowlisted libcuda scripts, {len(CTYPES_FILES)} ctypes files, {len(ALLOWED_UNLOCKED_ROOTS)} widths-only root)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
