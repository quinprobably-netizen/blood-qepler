#!/usr/bin/env python3
"""Judge the worker and the probe from outside: every driver call, every status, both streams and every byte.

  judge.py TREE          everything, in a tree where steps.sh has built the programs
  judge.py TREE NAME...  only these groups, such as faults

Three opinions that share no code with the Blood side:
  Model   what each run should look like, worked out here from the written rules, with bytes in "device" memory
  rules   what no log may ever show, whatever the model says
  check   the frozen check.py. It runs the image the fake library was given on the input the kernel found there

All of it is a CPU simulation. A pass says nothing about a GPU, a real driver or timing.
"""
import contextlib, ctypes, functools, hashlib, importlib.util, json, os, re, resource, shutil, signal, struct, subprocess, sys, tempfile, time
from pathlib import Path

PIN = "ce33dbc5b8fb3e6afccfcc9379b1c2bf40d5b600817350b7db8d8b9d88542226"  # swap.cubin in experiments/swap/reference/reference.sha256
GUARD, BLOCK, CANONICAL = 256, 256, 2
CONTEXT, FIRST, STRIDE = 0xC0A7E87000000001, 0x700500000100, 0x100010000
MODULE, FUNCTION = 0x90D01E0000000102, 0xF0C7104000000103  # of the first load
# In the order in which they are asked for.
DEVICE = {75: 3, 76: 7, 1: 1024, 2: 1024, 5: 2147483647, 8: 49152, 10: 32, 12: 65536}
PROPERTY = {0: 1024, 1: 256, 6: 37, 4: 12}
# Every status but success that cuda.h of CUDA 11.4 has a name for.
STATUSES = (*range(1, 9), 34, *range(100, 103), *range(200, 203), *range(205, 225), *range(300, 305), 400, 401, 500, 600, *range(700, 706), *range(708, 721), *range(800, 810), *range(900, 912), 999)
# After these the driver stays usable, if nothing else goes wrong. By call and by step.
FORGIVEN = {("cuInit", 100), ("cuInit", 101), ("cuDeviceGet", 100), ("cuDeviceGet", 101)}
FORGIVEN_STEPS = {("Init", 100), ("Init", 101), ("Device", 100), ("Device", 101)}
# What a block occupies, for (threads, registers of a thread). Worked out by hand: warps in fours, times 32 lanes' registers
# in steps of 256. The formula itself is in experiments/dispatch and nowhere else.
OCCUPIED = {(64, 12): 2048, (0, 12): 0, (32, 12): 2048, (63, 12): 2048, (65, 12): 2048, (128, 12): 2048, (129, 12): 4096, (1024, 12): 16384,
            (64, 16): 2048, (128, 16): 2048, (64, 17): 3072, (128, 17): 3072, (1024, 17): 24576, (64, 64): 8192, (1024, 64): 65536,
            (64, 65): 9216, (1024, 65): 73728, (64, 255): 32768, (256, 255): 65536, (257, 255): 98304, (1024, 255): 262144}
IN_USE, LATCHED = "the device may still be using it", "this process is quarantined"
# The calls of a good request, by number. 3 to 10 ask about the die.
OPEN, LOAD, FIND, DESCRIBE, ALLOCATE, WRITE, LOOK, LAUNCH, WAIT, READ, RELEASE = 11, 12, 13, 14, 18, 20, 22, 24, 25, 26, 28
CALLS = 31


def exchanged(data, mask=33):
    words = struct.unpack(f"<{len(data) // 4}I", data)
    return struct.pack(f"<{len(words)}I", *(words[i ^ mask] for i in range(len(words))))


def flipped(data): return bytes(b ^ 0xFF for b in data)
def sample(blocks, seed=1): return hashlib.shake_256(f"{seed} {blocks}".encode()).digest(BLOCK * blocks)


# --- MODEL ------------------------------------------------------------------------------------------------------------

def refused(why): return f"Cause.Refused {{ 0: {why} }}"
def denied(why): return f"Cause.Contradiction {{ 0: {why} }}"
def kept(why): return f"Cause.Kept {{ 0: {why} }}"
def failed(code): return f"Cause.Driver {{ 0: {999 if code < 0 else code} }}"
def shown(step, cause):
    name, _, role = step.partition(" ")
    return f"Trouble {{ step: Step.{name}{f' {{ 0: Role.{role} }}' if role else ''}, cause: {cause} }}"


def unsure(step, cause):
    """Whether the process is no good afterwards."""
    kind, _, rest = cause.partition(" ")
    # A stop before the comparison that would show whether a copy or the launch did its work.
    if kind == "Cause.Stopped": return step.split()[0] in ("Write", "Wait", "Read", "Verify")
    if kind != "Cause.Driver": return kind in ("Cause.Contradiction", "Cause.Kept")
    return (step, int(rest.split()[2])) not in FORGIVEN_STEPS


class End(Exception):
    def __init__(self, step, cause): self.trouble = (step, cause)


class Status(Exception): """What a call answers when it can't do its work."""


class Model:
    """One request. `faults` is {call number: (mode, code)}, the rest as in the FAKE_SWAP variables. SIGTERM ends the
    worker's request and quarantines the probe's process, which is `latching`."""

    def __init__(self, data, ordinal=1, faults={}, device={}, function={}, place={}, latching=False):
        self.data, self.ordinal, self.faults, self.place, self.latching = data, ordinal, faults, place, latching
        self.device, self.function = {**DEVICE, **device}, {**PROPERTY, **function}
        self.log, self.n, self.stopped, self.latched = ["loaded"], 0, False, False
        self.short = self.flip = self.stuck = None
        self.ready = self.context = self.module = 0
        self.slots, self.next, self.pending = [], FIRST, None
        self.launches = self.kernels = self.early = self.misuse = 0
        self.stderr, self.stdout, self.status = [], b"", 3
        self.request()
        self.log += [f"exchange launches={self.launches} kernels={self.kernels} early={self.early} misuse={self.misuse}",
                     f"exit calls={self.n} context={self.context} module={self.module} memory={len(self.slots)}"]

    # The library: a call does its work or not, and answers.
    def call(self, line, work):
        self.n += 1
        self.log.append(line)
        mode, code = self.faults.get(self.n, ("", 0))
        if mode == "stop": self.stopped, self.latched = not self.latching, self.latching
        self.short, self.flip = (code if mode == m else None for m in ("short", "flip"))
        if mode == "stick": self.stuck = code
        value, status = None, self.stuck or (code if mode in ("refuse", "late") else 0)
        if not self.stuck and mode not in ("refuse", "hollow"):
            try: value = work()
            except Status as e: status = status or e.args[0]
        self.log.append(f"  = {status}")
        return status, value

    def find(self):
        if not self.ready: raise Status(3)
        return 1
    def slot(self, address): return next(s for s in self.slots if s[0] <= address < s[0] + len(s[1]))
    def alloc(self, n):
        nth = 1 + (self.next - FIRST) // STRIDE
        at = max(FIRST, self.next - STRIDE) + self.place[nth] if nth in self.place else self.next
        self.next += STRIDE
        self.slots.append((at, bytearray(b"\xa5" * n)))
        self.log.append(f"  at {at:#x}")
        return at
    def free(self, at): self.misuse += self.pending is not None; self.slots.remove(next(s for s in self.slots if s[0] == at)); return 0
    def copied(self, to, data):
        """`to` after a copy of `data` over it, with this call's fault"""
        got = bytearray(data[:self.short] + to[len(data[:self.short]):])
        if self.flip is not None: got[self.flip] ^= 1
        return bytes(got)
    def write(self, at, data): self.misuse += self.pending is not None; self.slot(at)[1][:] = self.copied(self.slot(at)[1], data); return 0
    def read(self, at, host): self.early += self.pending is not None; return self.copied(host, bytes(self.slot(at)[1]))
    def launch(self, *cells): self.pending = cells; self.launches += 1; return 0
    def synchronize(self):
        if self.pending:
            (source, target), self.pending = self.pending, None
            data = self.slot(source)[1][GUARD:-GUARD]
            self.slot(target)[1][GUARD:-GUARD] = exchanged(data)
            self.kernels += 1
        return 0
    def set(self, name, value): setattr(self, name, value); return 1
    def drop(self, name): self.misuse += self.pending is not None; setattr(self, name, 0); self.pending = None if name == "context" else self.pending; return 0

    # The program.
    def go(self, step):
        if self.stopped: raise End(step, "Cause.Stopped")
        if self.latched: raise End(step, refused(LATCHED))
    def ask(self, step, line, work):
        self.go(step)
        code, value = self.call(line, work)
        if code: raise End(step, failed(code))
        return value
    def note(self, step, cause):
        if not self.troubles: self.stderr.append("failing: " + shown(step, cause))
        self.troubles.append((step, cause))

    def request(self):
        self.troubles, self.held, self.kernel = [], [], "ended"
        result = b""
        try: result = self.forward()
        except End as e: self.note(*e.trouble)
        self.backward()
        if not self.troubles:
            try: self.go("Publish")
            except End as e: self.note(*e.trouble)
        self.quarantined = self.latched or any(unsure(*t) for t in self.troubles)
        if self.troubles:
            self.stderr.append(f"{shown(*self.troubles[0])} cleanup={len(self.troubles) - 1} quarantined={str(self.quarantined).lower()}")
            self.stderr += [shown(*t) for t in self.troubles[1:]]
        else:
            self.status, self.stdout = 0, result

    def forward(self):
        data, d = self.data, self.ordinal
        n, blocks = len(data) + 2 * GUARD, len(data) // BLOCK
        frames = {"Input": b"\xb6" * GUARD + data + b"\xb6" * GUARD, "Output": b"\xc5" * GUARD + flipped(exchanged(data)) + b"\xc5" * GUARD}
        self.ask("Init", "cuInit flags=0", lambda: self.set("ready", 1))
        if self.ask("Device", f"cuDeviceGet ordinal={d}", self.find) is None: raise End("Device", denied("no device came back"))
        for which in DEVICE:
            value = self.ask("Qualify", f"cuDeviceGetAttribute attribute={which} device={d}", lambda: self.device[which])
            if value is None or value < 0: raise End("Qualify", denied(f"device attribute {which} has no value"))
        v = self.device
        k80 = (v[75], v[76]) == (3, 7)
        for lie, why in ((v[10] != 32, f"warps of {v[10]} lanes on compute capability 3.7"),
                         *((v[i] > most, f"{v[i]} {what}, more than the {most} of compute capability 3.7") for i, what, most in (
                             (1, "threads per block", 1024), (2, "lanes along x", 1024), (8, "shared bytes per block", 49152), (12, "registers per block", 65536))),
                         (v[2] > v[1], f"{v[2]} lanes along x in blocks of at most {v[1]} threads")):
            if k80 and lie: raise End("Qualify", denied(why))
        for short, why in ((not k80, "expected compute capability 3.7"), (min(v[1], v[2]) < 64, "the device has no blocks of 64 lanes"),
                           (v[5] == 0, "the device has no blocks"), (v[8] < 256, "not enough shared memory"),
                           (v[12] < 2048, "not enough registers for a block"), (v[5] < blocks, "too many blocks for this device")):
            if short: raise End("Qualify", refused(why))
        null = denied("null handle")
        if not self.ask("Open", f"cuCtxCreate_v2 flags=0 device={d}", lambda: self.set("context", 1)): raise End("Open", null)
        self.held.append(("Close", f"cuCtxDestroy_v2 context={CONTEXT:#x}", lambda: self.drop("context")))
        if not self.ask("Load", "cuModuleLoadData image=set", lambda: self.set("module", 1)): raise End("Load", null)
        self.held.append(("Unload", f"cuModuleUnload module={MODULE:#x}", lambda: self.drop("module")))
        if not self.ask("Find", f"cuModuleGetFunction module={MODULE:#x} name=swap", lambda: 1): raise End("Find", null)
        for which in PROPERTY:
            value = self.ask("Describe", f"cuFuncGetAttribute attribute={which} function={FUNCTION:#x}", lambda: self.function[which])
            if value is None or value < 0: raise End("Describe", denied(f"function attribute {which} has no value"))
        p = self.function
        for lie, why in ((p[0] > v[1], f"{p[0]} threads per block, more than the {v[1]} of the device"),
                         (not 12 <= p[4] <= 255, f"{p[4]} registers for code that uses 12"),
                         *((OCCUPIED[n, p[4]] > v[12], f"{n} threads with {p[4]} registers occupy {OCCUPIED[n, p[4]]}, more than the {v[12]} of a block")
                           for n in (64, p[0]) if p[0] <= v[1] and 12 <= p[4] <= 255),
                         (p[6] != 37, "the driver loaded code for another device"), (p[1] != 256, "the driver sees another shared size"),
                         (p[0] < 64, "the function has no blocks of 64 lanes")):
            if lie: raise End("Describe", denied(why))
        at = {}
        for role in frames:
            step = f"Allocate {role}"
            a = self.ask(step, f"cuMemAlloc_v2 bytes={n}", lambda: self.alloc(n))
            if a is None: raise End(step, null)
            if a not in at.values(): self.held.append((f"Free {role}", f"cuMemFree_v2 at={a:#x}", lambda a=a: self.free(a)))
            if a % 16: raise End(step, denied("address off a multiple of 16"))
            if any(a < b + n and b < a + n for b in at.values()): raise End(step, denied("not a new allocation"))
            at[role] = a
        for role, frame in frames.items(): self.ask(f"Write {role}", f"cuMemcpyHtoD_v2 to={at[role]:#x} bytes={n}", lambda: self.write(at[role], frame))
        def look(step, role, like):
            host = flipped(like)
            got = self.ask(step, f"cuMemcpyDtoH_v2 from={at[role]:#x} bytes={n}", lambda: self.read(at[role], host))
            return host if got is None else got
        for role, frame in frames.items():
            if look(f"Write {role}", role, frame) != frame: raise End(f"Write {role}", denied("the copy did not arrive"))
        self.go("Launch")
        self.kernel = "may run"
        source, target = at["Input"] + GUARD, at["Output"] + GUARD
        self.ask("Launch", f"cuLaunchKernel function={FUNCTION:#x} grid={blocks},1,1 block=64,1,1 shared=0 stream=0 extra=0 "
                 f"input={source:#x} output={target:#x}", lambda: self.launch(source, target))
        self.go("Wait")
        code, _ = self.call("cuCtxSynchronize", self.synchronize)
        self.kernel = "lost" if code else "ended"
        if code: raise End("Wait", failed(code))
        wanted = b"\xc5" * GUARD + exchanged(data) + b"\xc5" * GUARD
        sent, got = look("Read Input", "Input", frames["Input"]), look("Read Output", "Output", wanted)
        self.go("Verify")
        if sent != frames["Input"]: raise End("Verify", denied("the input or its guards changed"))
        if got != wanted: raise End("Verify", denied("the output is not the exchange of the input"))
        return got[GUARD:-GUARD]

    def backward(self):
        if self.kernel == "may run" and not self.latched:
            code, _ = self.call("cuCtxSynchronize", self.synchronize)
            if code: self.note("Wait", failed(code))
            self.kernel = "lost" if code else "ended"
        for step, line, work in reversed(self.held):
            if self.latched: self.note(step, kept(LATCHED)); continue
            if self.kernel != "ended": self.note(step, kept(IN_USE)); continue
            code, _ = self.call(line, work)
            if code: self.note(step, failed(code))


# --- RUNS -------------------------------------------------------------------------------------------------------------

class Wrong(Exception): pass


def need(ok, text):
    if not ok: raise Wrong(text)


@functools.cache
def test_only(path, *stamp):
    """Whether this program needs k80_fake_driver, which NVIDIA's driver lacks. Without that it would take any driver it finds."""
    names = subprocess.run(["nm", "-D", "--undefined-only", path], capture_output=True, text=True, env={"PATH": "/usr/bin", "LC_ALL": "C"}).stdout
    return re.search(r"^ *U k80_fake_driver$", names, re.M) is not None


class Run:
    """One process with the fake library, or with another one."""
    def __init__(self, bench, program, *args, stdin=b"", env={}, library="fake", act=None, stdout=subprocess.PIPE):
        # No live worker, whatever its name is. The name is looked at as well.
        file = (bench.tree / program).resolve()
        stamp = file.stat()
        if not test_only(file, stamp.st_dev, stamp.st_ino, stamp.st_size, stamp.st_mtime_ns, stamp.st_ctime_ns) or "live" in (Path(program).name + file.name).lower(): raise SystemExit(f"{program} is not a test worker. Nothing was started")
        self.box = Path(tempfile.mkdtemp(dir=bench.scratch))
        (self.box / "dump").mkdir()
        # The probe launches more than one kernel, and a dump holds one.
        dump = {"FAKE_SWAP_DUMP": str(self.box / "dump")} if program == "worker" else {}
        env = {"PATH": "/usr/bin", "LC_ALL": "C", "LD_LIBRARY_PATH": str(bench.tree / "lib" / library), "FAKE_CUDA_LOG": str(self.box / "log"), **dump, **env}
        p = subprocess.Popen([str(bench.tree / program), *map(str, args)], stdin=subprocess.PIPE, stdout=stdout, stderr=subprocess.PIPE, env=env, cwd=self.box)
        if act: act(self, p)
        try: self.stdout, self.stderr = p.communicate(stdin if p.stdin else None, timeout=20)
        except subprocess.TimeoutExpired: p.kill(); p.communicate(); raise Wrong(f"{program} {args} never ends") from None
        self.stdout, self.stderr, self.status = self.stdout or b"", self.stderr.decode(), p.returncode
        self.log = self.lines()
        bench.runs += 1
    def feed(self, p, data): p.stdin.write(data); p.stdin.close(); p.stdin = None
    def lines(self): return (self.box / "log").read_text().splitlines() if (self.box / "log").exists() else []
    def dumped(self, name): return (self.box / "dump" / name).read_bytes()


def accept(stdout, status):
    """What a reader has to ask before it uses a result. -> the bytes, or None"""
    head, newline, data = stdout.partition(b"\n")
    if status != 0 or not newline: return None
    try: done = json.loads(head)
    except ValueError: return None
    want = {"evidence": "cpu simulation", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return data if done == want else None


def calls(log):
    """-> [(name, line, status)], and that the log is nothing but calls between its first and its last two lines"""
    need(log and log[0] == "loaded" and log[-2].startswith("exchange ") and log[-1].startswith("exit "), f"not a whole log: {log[-3:]}")
    out = []
    for line in log[1:-2]:
        if line.startswith("  = "): out[-1][2] = int(line[4:])
        elif not line.startswith("  at "): out.append([line.split()[0], line, None])
    need(all(status is not None for *_, status in out), "a call did not return")
    return out


def rules(run, data, silent=()):
    """True for every run of the worker that ends by itself, whatever goes wrong in it. Reads only the log and the streams.
    `silent` has the numbers of the calls that did nothing and reported success. No program could tell for a release."""
    made = calls(run.log)
    names = [c[0] for c in made]
    bad = [c for c in made if c[2]]
    result = accept(run.stdout, run.status)
    need(run.status in (0, 2, 3), f"exit status {run.status}")
    need((result is not None) == (run.status == 0) and (run.status == 0 or not run.stdout), "bytes on stdout without a complete result")
    need(result is None or result == exchanged(data), "published a wrong result")
    need(result is None or not bad, "published although a call failed")
    need(result is None or not run.stderr, "published and complained")
    need(names.count("cuLaunchKernel") <= 1, "launched twice")
    release = ("cuMemFree_v2", "cuModuleUnload", "cuCtxDestroy_v2")
    if run.status == 3:
        first, summary, *more = run.stderr.splitlines()
        told = re.fullmatch(r"(Trouble \{.*\}) cleanup=(\d+) quarantined=(true|false)", summary)
        need(told and first == "failing: " + told[1] and int(told[2]) == len(more), f"another report than the documented one: {run.stderr}")
        left = not run.log[-1].endswith("context=0 module=0 memory=0") and not any(made[at - 1][0] in release for at in silent)
        for ends, why in ((left, "something is left"), (any((c[0], c[2]) not in FORGIVEN for c in bad), "a status that nobody forgives there")):
            need(not ends or told[3] == "true", f"{why}, and the process counts as good")
    if "cuLaunchKernel" in names:
        at = names.index("cuLaunchKernel")
        after = made[at + 1:]
        need(after and after[0][0] == "cuCtxSynchronize", "the launch is not followed by a synchronize")
        done = next((i for i, c in enumerate(after) if c[0] == "cuCtxSynchronize" and c[2] == 0), None)
        need(done is not None or len(after) == 1, "calls after a synchronize that failed")
    first = next((i for i, n in enumerate(names) if n in release), len(names))
    need(all(n in release for n in names[first:]), "a step forward after the first release")
    order = [release.index(n) for n in names[first:]]
    need(order == sorted(order), "releases out of order")
    released = [c[1] for c in made[first:]]
    need(len(released) == len(set(released)), "something was released twice")
    need(len(made) == int(re.search(r"calls=(\d+)", run.log[-1])[1]), "the count of calls is wrong")


class Bench:
    def __init__(self, tree):
        self.tree, self.runs, self.image = tree, 0, tree / "images/swap"
        self.scratch = Path(tempfile.mkdtemp(prefix="judge-"))
        spec = importlib.util.spec_from_file_location("check", tree / "swap_check/check.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)

    def worker(self, data, ordinal=1, faults={}, device={}, function={}, place={}, blame=None):
        """One request, compared with the model line for line. -> run, model"""
        says = lambda d: ";".join(f"{k} {v}" for k, v in d.items())
        env = {"FAKE_SWAP_DEVICE": says(device), "FAKE_SWAP_FUNCTION": says(function), "FAKE_SWAP_PLACE": says(place)}
        if faults: env["FAKE_CUDA_FAULT"] = ";".join(f"{at} {mode} {code}" for at, (mode, code) in faults.items())
        # Without a number of blocks it is the canonical exchange.
        blocks = len(data) // BLOCK
        run = Run(self, "worker", ordinal, self.image, *([] if blocks == CANONICAL else [blocks]), stdin=data, env={k: v for k, v in env.items() if v})
        model = Model(data, ordinal, faults, device, function, place)
        about = f"{env.get('FAKE_CUDA_FAULT', '')} {device or ''} {function or ''} {place or ''}".strip() or "good request"
        try:
            rules(run, data, [at for at, (mode, _) in faults.items() if mode == "hollow"])
            for what, got, want in (("log", run.log, model.log), ("stderr", run.stderr.splitlines(), model.stderr), ("status", [run.status], [model.status])):
                if got != want:
                    at = next((i for i, (g, w) in enumerate(zip(got, want)) if g != w), min(len(got), len(want)))
                    raise Wrong(f"{what} line {at}: got {got[at:at + 1]}, the model has {want[at:at + 1]}")
            need((accept(run.stdout, run.status) or b"") == model.stdout, "another result than the model's")
            need(not blame or blame in run.stderr.partition("\n")[0], f"does not say {blame!r}")
        except Wrong as e: raise Wrong(f"[{about}] {e}") from None
        shutil.rmtree(run.box) if not run.stdout else None
        return run, model

    def probe(self, *args, env={}, status=0):
        run = Run(self, "probe", *args, env=env)
        need(run.status == status and not run.stderr, f"probe {args[0]}: status {run.status}, {run.stderr!r}")
        return run, run.stdout.decode().splitlines()

    def file(self, data):
        path = self.scratch / f"image-{hashlib.sha256(data).hexdigest()[:16]}"
        path.write_bytes(data)
        return path


# --- GROUPS -----------------------------------------------------------------------------------------------------------

def good(b):
    """good requests, and the frozen checker on what the kernel was given"""
    k = b.check
    image = b.image.read_bytes()
    need(hashlib.sha256(image).hexdigest() == PIN, "the emitter wrote another image")
    count = 0
    for ordinal, blocks in ((0, CANONICAL), (1, CANONICAL), (0, 1), (1, 3), (1, 7), (0, 255)):
        data = sample(blocks, ordinal)
        run, model = b.worker(data, ordinal)
        need(model.status == 0 and model.n == CALLS and model.kernels == 1, "the model does not expect a result")
        need(run.dumped("image") == image, "the driver was given another image")
        need(run.dumped("input") == data, "the kernel found another input")
        # The launch as the log has it, not as anybody planned it.
        line = next(l for l in run.log if l.startswith("cuLaunchKernel"))
        sent = dict(w.split("=") for w in line.split()[1:])
        source, target = int(sent["input"], 0), int(sent["output"], 0)
        code, registers, marks, tile, barriers = k.layout(run.dumped("image"), "swap")
        k.meaning(code, registers, marks, tile, barriers, 33)
        live = [p for p in k.decode(code) if p[0] <= marks["exit"]]
        bank = {0x44: 0xDEAD}
        for off, v in ((0, source), (8, target)): bank[k.BANK + off], bank[k.BANK + off + 4] = v & k.M32, v >> 32
        memory = {source + 4 * i: w for i, (w,) in enumerate(struct.iter_unpack("<I", run.dumped("input")))}
        stored = {}
        for block in range(int(sent["grid"].split(",")[0])): stored.update(k.run_block(live, block, int(sent["block"].split(",")[0]), bank, memory, tile)[0])
        need(sorted(stored) == [target + 4 * i for i in range(len(data) // 4)], "the kernel leaves words unwritten")
        result = struct.pack(f"<{len(stored)}I", *(stored[a] for a in sorted(stored)))
        need(result == run.dumped("output") == accept(run.stdout, 0) == exchanged(data), "the checker and the result disagree")
        count += 1
    # Said or not, two blocks are two blocks. And the most that the fake library allocates.
    data = sample(CANONICAL)
    need(Run(b, "worker", 1, b.image, CANONICAL, stdin=data).log == Run(b, "worker", 1, b.image, stdin=data).log, "2 is not the canonical exchange")
    b.worker(sample(4094))
    return f"{count} requests re-run by check.py, and 4094 blocks"


def faults(b):
    """every call goes wrong in every way, also for good"""
    data, count = sample(CANONICAL), 0
    for at in range(1, CALLS + 1):
        for mode, codes in (("refuse", (1, 2, 100, 101, 500, 701, 201, 214, 400, 700, 709, 710, 911, 999, 12345, -5)), ("late", (1, 719, -5)), ("hollow", (0,)), ("stop", (0,)), ("stick", (1, 700))):
            for code in codes: b.worker(data, faults={at: (mode, code)}); count += 1
    return f"{count} requests, {CALLS} calls"


def copies(b):
    """copies that stop early or change a bit"""
    data, count = sample(CANONICAL), 0
    n = len(data) + 2 * GUARD
    for at in (WRITE, WRITE + 1, LOOK, LOOK + 1, READ, READ + 1):
        for mode, where in (("short", (0, 1, GUARD - 1, GUARD, GUARD + 4, n // 2, n - GUARD, n - 1)), ("flip", (0, GUARD - 1, GUARD, n // 2, n - GUARD, n - 1))):
            for some in where:
                _, model = b.worker(data, faults={at: (mode, some)}, blame="Cause.Contradiction"); count += 1
                need(model.status == 3 and model.quarantined, "the model lets a damaged copy pass")
        b.worker(data, faults={at: ("short", n)}); count += 1
    # The same bit changes on the way there and on the way back. The kernel has moved the word by then.
    for role in (0, 1):
        for where in (GUARD, GUARD + 260):
            need(b.worker(data, faults={WRITE + role: ("flip", where), LOOK + role: ("flip", where)})[1].status == 3 - 3 * role, "a change that the first look misses"); count += 1
    return f"{count} requests, down to one bit"


def pairs(b):
    """a second fault while things are given back"""
    data, count = sample(1), 0
    for at in (*range(OPEN, RELEASE), None):
        for mode in ("refuse", "stop") if at else ("",):
            first = {at: (mode, int(mode == "refuse"))} if at else {}
            end = Model(data, faults=first).n
            start = RELEASE if at is None else at + 1
            later = range(start, end + 1)
            for one in later: b.worker(data, faults={**first, one: ("refuse", 2)}); count += 1
            if len(later) > 1: b.worker(data, faults={**first, **{one: ("late", 3) for one in later}}); count += 1
    return f"{count} requests"


def answers(b):
    """a driver that misreports the die or the function"""
    data, count, most = sample(CANONICAL), 0, 2147483647
    lie, small = "cause: Cause.Contradiction", "cause: Cause.Refused"
    # The die: nothing is held yet, and nothing gets opened.
    for kind, cases in (
        (lie, (*({10: v} for v in (0, 16, 31, 33, 64, most)), *({1: v} for v in (1025, most)), *({2: v} for v in (1025, 65536, most)), {1: 63}, {1: 512}, {1: 0},
               *({8: v} for v in (49153, 65536, most)), *({12: v} for v in (65537, 131072, 131073, most)), {5: most, 1: 2048, 2: 2048})),
        (small, ({75: 2}, {75: 5}, {75: 0}, {76: 0}, {76: 5}, {76: 8}, {75: 5, 76: 0, 10: 64, 1: 2048}, {2: 63}, {2: 0}, {1: 63, 2: 63}, {5: 0}, {5: 1}, {8: 255}, {8: 0}, {12: 2047}, {12: 0})),
    ):
        for said in cases:
            _, model = b.worker(data, device=said, blame="Step.Qualify, " + kind); count += 1
            need(model.n == OPEN - 1 and model.quarantined == (kind == lie), f"{said}: {model.log[-1]}")
    # The function: the image is known and the die has room for it, so any other answer is wrong.
    for said in (*({0: v} for v in (0, 32, 63, 1025, most)), *({1: v} for v in (0, 255, 512, 49152, most)), *({6: v} for v in (0, 30, 35, 52, most)), *({4: v} for v in (0, 11, 256, most))):
        _, model = b.worker(data, function=said, blame="Step.Describe, " + lie); count += 1
        need(model.n == ALLOCATE - 1 + 2 and not model.launches and not model.slots, f"{said}: {model.log[-1]}")
    # What the function wants against what the die has: first the 64 lanes that we launch, then the function's own limit.
    for has, threads, registers, lanes, wants in ((2048, 64, 17, 64, 3072), (3071, 128, 17, 64, 3072), (2048, 1024, 255, 64, 32768), (2048, 129, 12, 129, 4096), (2048, 1024, 12, 1024, 16384),
                                                  (16383, 1024, 12, 1024, 16384), (65536, 1024, 65, 1024, 73728), (65536, 257, 255, 257, 98304), (65536, 1024, 255, 1024, 262144)):
        _, model = b.worker(data, device={12: has}, function={0: threads, 4: registers}, blame=f"{lanes} threads with {registers} registers occupy {wants}, more than the {has} of a block"); count += 1
        need(model.n == ALLOCATE - 1 + 2 and model.quarantined and not model.slots, f"{has} {threads} {registers}: {model.log[-1]}")
    b.worker(data, device={1: 512, 2: 512}, function={0: 1024}, blame="1024 threads per block, more than the 512 of the device"); count += 1
    for missing in (-1, -most):
        for which in DEVICE: b.worker(data, device={which: missing}, blame=f"device attribute {which} has no value"); count += 1
        for which in PROPERTY: b.worker(data, function={which: missing}, blame=f"function attribute {which} has no value"); count += 1
    # Just enough is enough, and so is the most.
    for device, function in (({5: CANONICAL, 1: 64, 2: 64, 8: 256}, {0: 64}), ({12: 2048}, {0: 128, 4: 16}), ({12: 3072}, {0: 128, 4: 17}), ({12: 16384}, {}), ({12: 65536}, {0: 1024, 4: 64}), ({12: 65536}, {0: 256, 4: 255}), ({1: 65, 2: 65, 8: 257}, {0: 65}), ({2: 64}, {})):
        need(b.worker(data, device=device, function=function)[1].status == 0, "refused what fits"); count += 1
    return f"{count} requests"


def places(b):
    """addresses that cannot be right"""
    data = sample(CANONICAL)
    n = len(data) + 2 * GUARD
    off, taken = "address off a multiple of 16", "not a new allocation"
    bad = (({1: 2}, off), ({1: 4}, off), ({1: 8}, off), ({2: 4}, off), ({2: n + 1}, off), ({2: n + 8}, off), ({2: 0}, taken), ({2: 16}, taken), ({2: GUARD}, taken), ({2: n - 16}, taken),
           ({2: -16}, taken), ({2: 16 - n}, taken))
    for place, why in bad:
        _, model = b.worker(data, place=place, blame=f"Cause.Contradiction {{ 0: {why} }}")
        # One address stands for two allocations, and it is freed once.
        need(model.quarantined and not model.launches and len(model.slots) == (place == {2: 0}), f"{place}: {model.log[-1]}")
    fine = ({1: 16}, {2: n}, {2: n + 16}, {2: -n})
    for place in fine: need(b.worker(data, place=place)[1].status == 0, f"refused {place}")
    return f"{len(bad)} refused before the launch, {len(fine)} accepted, neighbours on both sides among them"


def untouched(run, text):
    need(run.log == ["loaded", "exchange launches=0 kernels=0 early=0 misuse=0", "exit calls=0 context=0 module=0 memory=0"], f"called the driver: {run.log}")
    need(text in run.stderr + run.stdout.decode(), f"does not say {text!r}: {run.stderr}")


def images(b):
    """wrong images and the wrong partner"""
    good_image, other = b.image.read_bytes(), b.tree / "images/partner34"
    wrong = [other.read_bytes(), *(good_image[:i] + bytes([good_image[i] ^ 1]) + good_image[i + 1:] for i in range(0, len(good_image), 97))]
    for data in wrong:
        run = Run(b, "worker", 1, b.file(data), stdin=sample(CANONICAL))
        need(run.status == 3 and not run.stdout, "a wrong image got through")
        untouched(run, "the image does not match its manifest")
        rules(run, b"")
    # A manifest that describes the wrong image truthfully. Only the contract can tell now.
    damaged = b.check.damage(good_image)
    for label, data, _ in damaged:
        run, lines = b.probe("truthful", b.file(data), 33)
        need(len(lines) == 1 and lines[0].startswith("Trouble { step: Step.Check, cause: Cause.Refused"), f"{label}: {lines}")
        untouched(run, "cleanup=0 quarantined=false")
    run, _ = b.probe("truthful", other, 33)
    untouched(run, "the image exchanges with 34, not 33")
    run, _ = b.probe("truthful", b.image, 34)
    untouched(run, "the image exchanges with 33, not 34")
    # The fake library does what the image says, so the right partner is no accident. And the name comes from the manifest.
    named = b.tree / "images/another_name"
    words = struct.pack("<128I", *(0x5A000000 + i * 0x10203 for i in range(128)))
    for path, mask, entry in ((b.image, 33, "swap"), (other, 34, "swap"), (named, 33, "another_name")):
        run, lines = b.probe("truthful", path, mask, entry)
        need(lines == [f"result {hashlib.sha256(exchanged(words, mask)).hexdigest()}"], f"partner {mask} as {entry}: {lines}")
        need(any(l.startswith("cuModuleGetFunction") and l.endswith(f" name={entry}") for l in run.log), f"asked for another name than {entry}")
    for path, entry in ((named, "swap"), (b.image, "another_name"), (b.image, "")):
        run, lines = b.probe("truthful", path, 33, entry)
        need(lines[0].startswith("Trouble { step: Step.Check, cause: Cause.Refused"), f"{path.name} as {entry!r}: {lines}")
        untouched(run, "cleanup=0 quarantined=false")
    return f"{len(wrong)} against the pinned digest, {len(damaged) + 5} under a truthful one, partner 34 runs as 34, another name under its own"


def damage(b):
    """what the fake library itself makes of damaged images"""
    image = b.image.read_bytes()
    table = struct.unpack_from("<Q", image, 40)[0]
    rows = [struct.unpack_from("<IIQQQQIIQQ", image, table + 64 * i) for i in range(struct.unpack_from("<H", image, 60)[0])]
    names = rows[struct.unpack_from("<H", image, 62)[0]][4]
    row = {image[names + r[0]:image.index(0, names + r[0])].decode(): (table + 64 * i, r) for i, r in enumerate(rows)}
    text, info, shared = row[".text.swap"], row[".nv.info.swap"], row[".nv.shared.swap"]
    start = text[1][4]
    def changed(at, form, value): return image[:at] + struct.pack(form, value) + image[at + struct.calcsize(form):]
    def run(label, data):
        # Any undefined behaviour kills this library, so an answer also says that there was none.
        done = subprocess.run([sys.executable, "-IB", __file__, "--raw", b.tree / "lib/strict/libcuda.so.1", b.file(data)], capture_output=True, text=True, timeout=20)
        need(done.returncode == 0 and done.stdout, f"{label}: {done.returncode} {done.stderr}")
        return done.stdout.split()
    need(run("none", image) == ["synchronize", "0", "right"], "the good image")
    noticed = []
    for label, data, _ in b.check.damage(image):
        spots = [i - start for i, (x, y) in enumerate(zip(image, data)) if x != y]
        # Code only. The schedule in the control words means nothing to a CPU, and tables are the contract's business.
        if len(data) != len(image) or not all(0 <= s < 192 and s % 64 >= 8 for s in spots): continue
        step, code, result = run(label, data)
        need(code != "0" or result == "wrong", f"{label}: status {code}, {result} result")
        noticed.append(code)
    need(len(noticed) > 20, "too few of them reach the kernel")
    # Every register that an instruction names, replaced by one that the image has not asked for. No lane may store a word
    # then, also not the ones before the lane that is found out.
    code, _, marks, _, _ = b.check.layout(image, "swap")
    lines, operands = [p for p in b.check.decode(code) if p[0] < marks["exit"]], 0
    def with_register(at, bit, register): return changed(start + at, "<Q", struct.unpack_from("<Q", code, at)[0] & ~(255 << bit) | register << bit)
    for at, op, _, listing in lines:
        named = next(bits for bits, _, name in b.check.OPS.values() if name == op)
        for bit in (2, 10, 42):
            if not named >> bit & 1 or (bit == 42 and op not in ("imad", "madhix")): continue  # A number covers bit 42 elsewhere.
            for register in (12, 254, 255):
                got = run(listing, with_register(at, bit, register)); operands += 1
                need(got == ["synchronize", "719", "untouched"], f"{listing} with R{register} at bit {bit}: {got}")
    # An address takes two registers, and the second one is not named. And the store of a value that nobody has worked out.
    for at, op, f, listing in lines:
        if op in ("ld", "st"): need(run(listing, with_register(at, 10, 11)) == ["synchronize", "719", "untouched"], f"{listing} at R11 and R12"); operands += 1
    (shuffled, _, f, _), (_, _, last, _) = lines[-2:]
    need(f["d"] == last["d"] and sum(p[2]["d"] == f["d"] for p in lines[:-2] if p[1] not in ("st", "sts", "bar")) == 0, "the store takes something else than the shuffle's result")
    need(run("unwritten", with_register(shuffled, 2, f["a"])) == ["synchronize", "719", "untouched"], "stored a register that nobody wrote")
    # The records for the parameters, and the size of the shared memory.
    at, stop, records = info[1][4], info[1][4] + info[1][5], []
    while at < stop:
        tag = struct.unpack_from("<I", image, at)[0]
        length = tag >> 16 if tag & 255 == 4 else 0
        if tag & 0xFFFF == 0x1704: records.append(at)
        at += 4 + length
    need(len(records) == 2, "not two parameter records")
    one, two = (image[r:r + 16] for r in records)
    tables = [("the same parameter twice", image.replace(two, one, 1)), ("the other one twice", image.replace(one, two, 1)),
              ("one place for both", image[:records[0] + 8] + struct.pack("<I", struct.unpack_from("<I", two, 8)[0] >> 16 << 16 | struct.unpack_from("<I", one, 8)[0] & 0xFFFF) + image[records[0] + 12:]),
              ("records that end early", changed(info[0] + 32, "<Q", records[1] + 12 - info[1][4])),
              ("a record longer than the rest", changed(records[1] + 2, "<H", 0xFFFF)),
              ("too much shared memory", changed(shared[0] + 32, "<Q", 49153)), ("no shared memory", changed(shared[0] + 32, "<Q", 0)),
              ("shared memory beyond 32 bits", changed(shared[0] + 32, "<Q", 1 << 32 | 256)), ("code without bytes", changed(text[0] + 4, "<I", 8))]
    for label, data in tables:
        got = run(label, data)
        need(data != image and got[:2] in (["find", "500"], ["load", "200"]), f"{label}: {got}")
    return (f"{len(noticed)} damaged kernels, {sum(c != '0' for c in noticed)} stopped and {noticed.count('0')} with a wrong result, "
            f"{operands} operands and {len(tables)} tables refused, with traps for undefined behaviour")


def raw(library, path):
    """The fake library without any Blood. Prints the last step, its status, and what the output is."""
    library = os.path.realpath(library)  # a bare name would be looked for among the system's libraries, past what nm read
    syms = subprocess.run(["nm", "-D", "--defined-only", library], capture_output=True, text=True, env={"PATH": "/usr/bin", "LC_ALL": "C"}).stdout
    if not re.search(r"\bT k80_fake_driver$", syms, re.M): raise SystemExit(f"{library} is not the fake library (no k80_fake_driver)")
    lib, image = ctypes.CDLL(library), Path(path).read_bytes()
    if lib.k80_fake_driver() != 1: raise SystemExit(f"{library}: k80_fake_driver refused")
    u64, i32, ref, size = ctypes.c_uint64, ctypes.c_int, ctypes.byref, ctypes.c_size_t
    device, context, module, function, spots = i32(), u64(), u64(), u64(), (u64(), u64())
    data, got = sample(CANONICAL), ctypes.create_string_buffer(CANONICAL * BLOCK)
    cells = (ctypes.c_void_p * 2)(*(ctypes.addressof(s) for s in spots))
    for step, call in (
        ("init", lambda: lib.cuInit(0)), ("device", lambda: lib.cuDeviceGet(ref(device), 0)), ("context", lambda: lib.cuCtxCreate_v2(ref(context), 0, device)),
        ("load", lambda: lib.cuModuleLoadData(ref(module), image)), ("find", lambda: lib.cuModuleGetFunction(ref(function), module, b"swap")),
        *(("allocate", lambda s=s: lib.cuMemAlloc_v2(ref(s), size(len(data)))) for s in spots), ("write", lambda: lib.cuMemcpyHtoD_v2(spots[0], data, size(len(data)))),
        ("launch", lambda: lib.cuLaunchKernel(function, CANONICAL, 1, 1, 64, 1, 1, 0, None, cells, None)), ("synchronize", lib.cuCtxSynchronize),
    ):
        code = call()
        if code and step != "synchronize": return print(step, code, "none")
    need(lib.cuMemcpyDtoH_v2(got, spots[1], size(len(data))) == 0, "no output")
    print(step, code, "right" if got.raw == exchanged(data) else "untouched" if got.raw == b"\xa5" * len(data) else "wrong")


def stale(b):
    """released and stale things, an early read, and a process after a fault"""
    result = hashlib.sha256(exchanged(struct.pack("<128I", *(0x5A000000 + i * 0x10203 for i in range(128))))).hexdigest()
    run = Run(b, "probe", "stale", b.image, env={"FAKE_SWAP_PLACE": "3 0;5 0"})
    lines = run.stdout.decode().splitlines()
    foreign = "not a live buffer of this context"
    want = ["released module: expected one module in an open session", "released module: attribute 400, launch 400", "stale plan: launch 400",
            f"buffers of the first session: {foreign}", "the same allocations, adopted again: planned", "launch 0", "early read: as before the launch", f"after the wait: {result}",
            "freed output: the address is back", f"freed output: {foreign}, {foreign}", "the buffer that has its address: planned",
            f"released input: {foreign}", "released input: launch 0", "released input: synchronize 700",
            "next context: the handle is back, the address is back", f"a buffer from before: {foreign}, {foreign}", "the buffer that has its address: planned"]
    for i, line in enumerate(want): need(lines[i:i + 1] == [line], f"probe stale: {lines[i:i + 1]}, expected {line!r}")
    need(run.status == 0 and not run.stderr and len(lines) == len(want), f"probe stale: status {run.status}, {lines[len(want):]} {run.stderr!r}")
    need(run.log[-2:] == ["exchange launches=2 kernels=1 early=1 misuse=0", "exit calls=48 context=0 module=0 memory=0"], f"probe stale: {run.log[-2:]}")
    # Two requests in one process. The second one runs only if the first left no doubt about the driver.
    good_line = f"result {result}"
    run, lines = b.probe("twice", b.image)
    need(lines == [good_line] * 2 and run.log[-1] == f"exit calls={2 * CALLS} context=0 module=0 memory=0", f"probe twice: {lines}")
    names = [c[0] for c in calls(run.log)]
    need(names[CALLS:] == names[:CALLS], "the second request differs")
    latched, count = shown("Check", refused(LATCHED)) + " cleanup=0 quarantined=true", 1
    # A release that does nothing is left out: there is no way to notice, and it is among the good runs in `faults`.
    for mode, code, last in (("refuse", 1, CALLS), ("refuse", 100, CALLS), ("refuse", 710, CALLS), ("refuse", 701, CALLS), ("hollow", 0, RELEASE - 1)):
        for at in range(1, last + 1):
            model = Model(sample(CANONICAL), faults={at: (mode, code)})
            run, lines = b.probe("twice", b.image, env={"FAKE_CUDA_FAULT": f"{at} {mode} {code}"})
            need(lines == model.stderr[1:] + [latched if model.quarantined else good_line], f"{at} {mode} {code}: {lines}")
            need(len(calls(run.log)) == model.n + (0 if model.quarantined else CALLS), f"{at} {mode} {code}: {run.log[-1]}")
            count += 1
    return f"1 stale module and plan, 5 stale buffers, 2 of them with an address that is in use again, 1 early read, {count} pairs of requests"


def table(b):
    """every status at every call, and whether the process still counts as good"""
    data, count, good = sample(1), 0, set()
    codes = (*STATUSES, 12345, -5)
    need(len(set(codes)) == 88, "not every status once")
    for at in range(1, CALLS + 1):
        for code in codes:
            _, model = b.worker(data, faults={at: ("refuse", code)}); count += 1
            if not model.quarantined: good.add((at, code))
    # b.worker has compared every verdict with the model's. This is the same by number of call, written down once more.
    need(good == {(1, 100), (1, 101), (2, 100), (2, 101)}, f"the model forgives {sorted(good)}")
    return f"{count} requests, {CALLS} calls with {len(codes)} statuses, {len(good)} of them forgiven"


def stops(b):
    """a caller that wants to stop during a call, with nobody but swapbind.run to notice"""
    data = struct.pack("<128I", *(0x5A000000 + i * 0x10203 for i in range(128)))
    doubt = 0
    for at in range(1, CALLS + 1):
        model = Model(data, faults={at: ("stop", 0)})
        run, lines = b.probe("stopping", b.image, env={"FAKE_CUDA_FAULT": f"{at} stop 0"})
        need(lines == model.stderr[1:], f"stop in call {at}: {lines}, the model has {model.stderr[1:]}")
        need(run.log == model.log, f"stop in call {at}: {run.log[-4:]}")
        # From the last allocation, after which the first copy would come, to the last copy back, but for the last look.
        need(model.quarantined == (at in range(WRITE - 1, READ + 2) and at != LOOK + 1), f"stop in call {at}: the model says {model.quarantined}")
        doubt += model.quarantined
        # Then a second request in the same process, which nobody wants to end. It runs, or it is refused before any call.
        second = f"{shown('Check', refused(LATCHED))} cleanup=0 quarantined=true" if model.quarantined else f"result {hashlib.sha256(exchanged(data)).hexdigest()}"
        run, lines = b.probe("again", b.image, env={"FAKE_CUDA_FAULT": f"{at} stop 0"})
        need(lines == model.stderr[1:] + [second], f"stop in call {at}, then a second request: {lines}, expected {second}")
        need(len(calls(run.log)) == model.n + (0 if model.quarantined else CALLS), f"stop in call {at}, then a second request: {run.log[-1]}")
    return f"{CALLS} requests, {doubt} of them end the process, and no result. {CALLS} more with a second request, {doubt} of those refused"


def review(b):
    """the sequences that broke an earlier version, each with the answer written down here"""
    wrong, count, data = [], 0, sample(CANONICAL)
    def tried(name, ok, said):
        nonlocal count
        count += 1
        if not ok: wrong.append(f"{name} [{' | '.join(said)[:150]}]")
    for name, device, function in (("P1-1 12=65537", "12 65537", ""), ("P1-1 12=131072", "12 131072", ""), ("P1-1 12=2048 4=17", "12 2048", "4 17"),
                                   ("P1-1 12=2048 4=255", "12 2048", "4 255"), ("P1-1 12=65536 0=1024 4=255", "12 65536", "0 1024;4 255")):
        run = Run(b, "worker", 1, b.image, stdin=data, env={"FAKE_SWAP_DEVICE": device, "FAKE_SWAP_FUNCTION": function})
        tried(name, run.status == 3 and not run.stdout and "Cause.Contradiction" in run.stderr and "quarantined=true" in run.stderr, run.stderr.splitlines()[1:] or ["published"])
    twice = [("P1-2", plan) for plan in ("3 refuse 101", "3 refuse 100", "13 refuse 500", "14 refuse 2", *(f"20 refuse {code}" for code in (1, 2, 100, 101, 500, 701)),
                                         "24 refuse 500", *(f"26 refuse {code}" for code in (701, 100, 1)))]
    for name, plan in twice + [("P2-1", "26 short 0;27 refuse 1"), ("P2-1", "20 short 0;21 refuse 1"), ("P2-1", "24 late 701;25 hollow 0")]:
        _, lines = b.probe("twice", b.image, env={"FAKE_CUDA_FAULT": plan})
        tried(f"{name} {plan}", "quarantined=true" in lines[0] and lines[-1] == shown("Check", refused(LATCHED)) + " cleanup=0 quarantined=true", lines)
    for plan in ("26 short 0;27 stop 0", "24 hollow 0;27 stop 0"):
        run = Run(b, "worker", 1, b.image, stdin=data, env={"FAKE_CUDA_FAULT": plan})
        tried(f"P2-1 {plan}", run.status == 3 and not run.stdout and "quarantined=true" in run.stderr, run.stderr.splitlines()[1:])
    for plan in ("28 stop 0", "31 stop 0"):
        _, lines = b.probe("stopping", b.image, env={"FAKE_CUDA_FAULT": plan})
        tried(f"P2-2 {plan}", lines == [shown("Publish", "Cause.Stopped") + " cleanup=0 quarantined=false"], lines)
    need(count == 26, f"{count} sequences")
    need(not wrong, f"{len(wrong)} of {count}: " + "; ".join(wrong))
    return f"{count} sequences"


def latched(b):
    """somebody else quarantines the process in the middle of every call"""
    data = struct.pack("<128I", *(0x5A000000 + i * 0x10203 for i in range(128)))
    for at in range(1, CALLS + 1):
        for more in ({}, {at: ("refuse", 1)}) if at > 1 else ({},):
            # The call before the one that latches fails in the second round, so this one is a release or the wait.
            plan = {at: ("stop", 0)} if not more else {at - 1: ("refuse", 1), at: ("stop", 0)}
            model = Model(data, faults=plan, latching=True)
            run, lines = b.probe("latched", b.image, env={"FAKE_CUDA_FAULT": ";".join(f"{i} {mode} {code}" for i, (mode, code) in plan.items())})
            need(run.log == model.log, f"latched in call {at}: {run.log[-4:]}, the model has {model.log[-4:]}")
            need(lines == (model.stderr[1:] or [f"result {hashlib.sha256(model.stdout).hexdigest()}"]), f"latched in call {at}: {lines}")
            if model.latched: need(len(calls(run.log)) == at and lines[0].endswith("quarantined=true"), f"latched in call {at}, and it went on")
    return f"{2 * CALLS - 1} requests, no call after it, not even a release"


def sizes(b):
    """sizes that are wrong, refused before the first call and before anything is allocated for them"""
    run, lines = b.probe("sizes", b.image)
    want = [("0", "invalid block count"), ("1", "expected 256 bytes of input, not 512"), ("3", "expected 768 bytes of input, not 512"),
            (str(0x17FFFFE), "expected 6442450432 bytes of input, not 512"), (str(0x17FFFFF), f"no die has room for two buffers of {0x17FFFFF} blocks"),
            (str(0x2000000), None), (str(0x2000001), None), (str(2**64 - 1), "invalid block count"), ("canonical", "expected 512 bytes of input, not 256")]
    need(len(lines) == len(want), f"{lines}")
    for line, (label, why) in zip(lines, want):
        need(line.startswith(f"{label}: Trouble {{ step: Step.Check, cause: Cause.Refused") and line.endswith(" cleanup=0 quarantined=false"), line)
        need(why is None or f"Cause.Refused {{ 0: {why} }}" in line, line)
    untouched(run, "canonical: ")
    return f"{len(want)}, up to 2^64 - 1 blocks"


def requests(b):
    """requests that are no good, and libraries that are not the fake"""
    data, image = sample(CANONICAL), b.image.read_bytes()
    pipe, huge = b.scratch / "pipe", b.scratch / "huge"
    os.mkfifo(pipe)
    # Holes. Nobody could read it in time, or hold it. Some build machines limit the size of a file, or count the holes.
    limit = resource.getrlimit(resource.RLIMIT_FSIZE)[0]
    with open(huge, "wb") as f: f.truncate(1 << 40 if limit == resource.RLIM_INFINITY else min(1 << 40, limit // 4))
    bad = [([], data), ([1], data), ([1, b.image, 2, "x"], data), *(([d, b.image], data) for d in ("", "01", "+1", "-1", " 1", "1 ", "2147483648", "x")),
           *(([1, b.image, n], data) for n in ("", "0", "02", "+2", "-2", "2 ", "4095", "18446744073709551618", "x")),
           *(([1, path], data) for path in (b.tree / "missing", b.tree, "/dev/zero", pipe, huge, b.file(b""), b.file(image[:-1]), b.file(image + b"\0"))),
           *(([1, b.image], bytes(n)) for n in (0, 1, 256, 511, 513, 768)), *(([1, b.image, n], bytes(256 * n + more)) for n in (1, 3, 4094) for more in (-1, 1))]
    for args, stdin in bad:
        run = Run(b, "worker", *args, stdin=stdin)
        need(run.status == 2 and not run.stdout, f"{args} with {len(stdin)} bytes: status {run.status}")
        untouched(run, "expected ORDINAL IMAGE")
    # One byte too many settles it. Nobody waits for the end of the input.
    def leave_open(run, p):
        p.stdin.write(data + b"\0"); p.stdin.flush()
        end = time.monotonic() + 10
        while p.poll() is None and time.monotonic() < end: time.sleep(0.002)
        if p.poll() is None: p.kill(); raise Wrong("waits for the end of the input")
    run = Run(b, "worker", 1, b.image, act=leave_open)
    need(run.status == 2, f"input without an end: status {run.status}")
    run = Run(b, "worker", 2, b.image, stdin=data)
    rules(run, data)
    need("Step.Device, cause: Cause.Driver { 0: 101 }" in run.stderr and run.log[-1].startswith("exit calls=2 context=0"), "a third die")
    # The first has no lock, so the loader stops. The second has one that says no. Both abort at any driver call.
    run = Run(b, "worker", 1, b.image, stdin=data, library="stub")
    need(run.status == 127 and "undefined symbol: k80_fake_driver" in run.stderr and not run.stdout and "start-up" not in run.stderr, f"a library without the lock: {run.status} {run.stderr}")
    run = Run(b, "worker", 1, b.image, stdin=data, library="other")
    need(run.status == 3 and "this library is not the fake" in run.stderr and not run.stdout and run.stderr.startswith("start-up code\n"), f"a library that says no: {run.status} {run.stderr}")
    # Each driver name is bound at start. A library without it never gets as far as that lock, or its own start-up code.
    lacking = sorted(p.name for p in (b.tree / "lib/without").iterdir() if p.is_dir())
    need(len(lacking) == 15, f"{len(lacking)} libraries")
    for name in lacking:
        run = Run(b, "worker", 1, b.image, stdin=data, library=f"without/{name}")
        need(run.status == 127 and f"undefined symbol: {name}" in run.stderr and not run.stdout and "start-up" not in run.stderr, f"a library without {name}: {run.status} {run.stderr}")
    return f"{len(bad) + 2} requests, {len(lacking) + 2} libraries"


def asked(b, why, *args):
    """What binary.py says. `why` has to be in it if it refuses, and is empty if it may not."""
    done = subprocess.run([sys.executable, "-IB", b.tree / "experiments/swapbind/binary.py", *map(str, args)], capture_output=True, text=True, timeout=20)
    need((done.returncode == 0 and not why) or (done.returncode == 1 and why and done.stderr.startswith("FAILED") and why in done.stderr),
         f"binary.py {args[0]}, expected {why or 'a pass'!r}: {done.returncode} {done.stderr}")
    return done.stdout


def binaries(b):
    """programs and signatures that binary.py has to turn down, and that it has seen every program here"""
    names, count = (b.tree / "linked").read_text().split(), 0
    seen = (b.tree / "looked-at").read_text().splitlines() if (b.tree / "looked-at").exists() else []
    for program in ("emitter/emit", "worker", "probe"):
        need(f"{hashlib.sha256((b.tree / program).read_bytes()).hexdigest()}  {program}" in seen, f"{program} ran, and binary.py has not seen it")
    tried = lambda *args: asked(b, *args)
    @contextlib.contextmanager
    def built(name, calls, *flags, more="", library=("-Wl,--no-as-needed", "./libstub.so")):
        """A program that needs libcuda.so.1, some of them without the lock. Never executable, and gone after its use."""
        folder = Path(tempfile.mkdtemp(dir=b.scratch))
        try:
            (folder / "stub.c").write_text("".join(f"int {n}(void) {{ return 34; }}\n" for n in {*names, *calls}))
            (folder / "main.c").write_text("#include <stdio.h>\n" + "".join(f"int {n}(void);\n" for n in calls) + more + f"int main(void) {{ return puts(\"\") {''.join(f'+ {n}()' for n in calls)}; }}\n")
            for command in (["-shared", "-fPIC", "-nostdlib", "-Wl,-soname,libcuda.so.1", "-o", "libstub.so", "stub.c"], ["-fPIE", "-pie", "-Wl,-z,relro,-z,now", "-o", name, "main.c", *library, *flags]):
                subprocess.run(["clang", *command], cwd=folder, check=True, capture_output=True, timeout=20, umask=0o111)
            yield folder / name
        finally:
            shutil.rmtree(folder)
    for why, calls, flags, more in (
        ("", names, (), ""), ("binds lazily", names, ("-Wl,-z,lazy",), ""), ("asks the loader for ['RUNPATH']", names, ("-Wl,-rpath,/nowhere",), ""),
        ("'RPATH']", names, ("-Wl,-rpath,/nowhere", "-Wl,--disable-new-dtags"), ""), ("needs [", names, ("-lm",), ""), ("no position-independent", names, ("-no-pie", "-fno-PIE"), ""),
        ("write and execute", names, ("-Wl,-z,execstack",), ""), ("stay open", names, ("-Wl,-z,norelro",), ""), ("differ by ['cuCtxGetCurrent']", [*names, "cuCtxGetCurrent"], (), ""),
        ("differ by ['k80_fake_driver']", [n for n in names if n != "k80_fake_driver"], (), ""), ("imports k80_fake_driver, which nobody expects", names, (), "#pragma weak k80_fake_driver\n"),
        ("can load libraries: ['dlopen']", names, (), "#include <dlfcn.h>\nvoid *(*volatile open_it)(const char *, int) = dlopen;\n"), ("exports ['cuOwn']", names, ("-rdynamic",), "int cuOwn(void) { return 0; }\n"),
    ):
        with built("program", calls, *flags, more=more) as path:
            tried(why, "program", path, "libcuda.so.1", *names); count += 1
    # The emitter's kind: no driver name, and no library but libc. Then one whose driver name comes from a library that
    # calls itself libc, and the worker, which is no such program.
    tried("", "alone", b.tree / "emitter/emit"); count += 1
    for why, calls, flags, more, library in (
        ("needs [", [], (), "", ("-Wl,--no-as-needed", "./libstub.so")), ("needs [", [], ("-Wl,--no-as-needed", "-lm"), "", ()),
        ("can load libraries: ['dlopen']", [], (), "#include <dlfcn.h>\nvoid *(*volatile open_it)(const char *, int) = dlopen;\n", ()),
    ):
        with built("alone", calls, *flags, more=more, library=library) as path:
            tried(why, "alone", path); count += 1
    own = Path(tempfile.mkdtemp(dir=b.scratch))
    (own / "stub.c").write_text("int cuInit(void) { return 34; }\n")
    (own / "main.c").write_text("int cuInit(void);\nvoid _start(void) { cuInit(); for (;;); }\n")
    for command in (["-shared", "-fPIC", "-nostdlib", "-Wl,-soname,libc.so.6", "-o", "libstub.so", "stub.c"], ["-fPIE", "-pie", "-nostdlib", "-Wl,-z,relro,-z,now", "-o", "alone", "main.c", "./libstub.so"]):
        subprocess.run(["clang", *command], cwd=own, check=True, capture_output=True, timeout=20)
    tried("differ by ['cuInit']", "alone", own / "alone"); count += 1
    tried("needs [", "alone", b.tree / "worker"); count += 1
    # Asked for nothing, it may not pass.
    tried("no driver names to look for", "program", b.tree / "emitter/emit", "libcuda.so.1"); count += 1
    tried("no driver names to look for", "library", b.tree / "lib/fake/libcuda.so.1"); count += 1
    # Packed relocations, as in Blood's optimized builds. The loader hears of them through a version, and so does the reader.
    pointers = "static int cell[64]; int *volatile spots[] = {" + ", ".join(f"&cell[{i}]" for i in range(64)) + "};\n"
    with built("small", names, "-Wl,-z,pack-relative-relocs", more=pointers) as small:
        need("Wants glibc 2.36." in tried("", "program", small, "libcuda.so.1", *names), "packed relocations go unsaid"); count += 1
        small.write_bytes(small.read_bytes().replace(b"GLIBC_ABI_DT_RELR", b"GLIBC_ABI_DT_RELX"))
        tried("do not go together", "program", small, "libcuda.so.1", *names); count += 1
    tried("lacks ['cuInit']", "library", b.tree / "lib/without/cuInit/libcuda.so.1", *names); count += 1
    table, ir = b.scratch / "table", b.scratch / "one.ll"
    table.write_text("cuInit i32 i32\ncuMemFree_v2 i32 i64\n")
    one, two = "declare i32 @cuInit(i32 noundef)", "declare i32 @cuMemFree_v2(i64)"
    for why, text, wanted in (
        ("", one, ["cuInit"]), ("", f"{one}\n{two}", ["cuInit", "cuMemFree_v2"]), ("cuInit is", "declare i32 @cuInit(i64)", ["cuInit"]), ("cuInit is", "declare i64 @cuInit(i32)", ["cuInit"]),
        ("cuInit is", "declare i32 @cuInit(i32, i32)", ["cuInit"]), ("cuMemFree_v2 is", "declare i32 @cuMemFree_v2(i32)", ["cuMemFree_v2"]), ("['cuMemFree'] are not in the table", "declare i32 @cuMemFree(i64)", ["cuInit"]),
        ("lacks ['cuInit', 'cuMemFree_v2']", "", ["cuInit", "cuMemFree_v2"]), ("lacks ['cuMemFree_v2']", one, ["cuInit", "cuMemFree_v2"]), ("also has ['cuMemFree_v2']", f"{one}\n{two}", ["cuInit"]),
        ("table lacks ['cuMemAlloc_v2']", one, ["cuInit", "cuMemAlloc_v2"]), ("no C functions to look for", "", []), ("no C functions to look for", one, []),
    ):
        ir.write_text(text + "\n"); tried(why, "abi", table, ir, *wanted); count += 1
    empty = b.scratch / "empty"; empty.mkdir()
    tried("no IR in", "abi", table, empty, "cuInit"); count += 1
    return f"{count - 5} refused, 5 accepted, {len(seen)} programs seen"


def signatures(b):
    """both sides of the C ABI, in the files that the programs are made of and as the build compiles them"""
    mode, linked, count = (b.tree / "mode").read_text().strip() if (b.tree / "mode").exists() else "", (b.tree / "linked").read_text().split(), 0
    need(mode in ("dev", "release"), "nobody wrote down which build this is")
    level = {"dev": "O0", "release": "O3"}[mode]
    latch = ["k80_quarantine", "k80_quarantined"]
    # What Blood calls: all but the launch, which goes through a C function of ours. The binding's own is linked and not called.
    called = [n for n in linked if n != "cuLaunchKernel"] + ["k80_launch_swap", *latch]
    shared = {"bind-launch.ll": ["cuLaunchKernel", "k80_launch_swap"], "cuda-launch.ll": ["cuLaunchKernel", "k80_launch_pointwise", *latch]}
    stop, probes = ["swap_listen", "swap_stopped"], ["swapprobe_latch_on_sigterm", "swapprobe_stop_on_sigterm", "swapprobe_stopped"]
    sides = {"fake.ll": linked}
    for program, own, more in (("worker", {"worker-stop.ll": stop}, stop), ("probe", {"probe-latch.ll": ["k80_quarantine", *probes]}, probes)):
        folder, files = b.tree / "ir" / program, {**shared, **own}
        made = dict(line.split(" ", 1) for line in (folder / "options").read_text().splitlines())
        need({p.relative_to(folder).as_posix() for p in folder.rglob("*.ll")} == set(made), f"{program}: IR without its options, or the other way round")
        need({name for name in made if "/" not in name} == set(files), f"{program}: other C files than expected: {sorted(made)}")
        for name, options in made.items(): need(re.findall(r"(?:^| )-(O\S*)", options) == [level], f"{program}/{name}: a {mode} build with {options}")
        for name in files:
            asked(b, "", "level", level, folder / name)
            asked(b, "and the build takes", "level", {"O0": "O3", "O3": "O0"}[level], folder / name); count += 1
        sides |= {f"{program}/{name}": wanted for name, wanted in files.items()} | {f"{program}/blood": called + more}
    short = b.scratch / "short.ll"
    for place, wanted in sides.items():
        asked(b, "", "abi", b.tree / "ir.txt", b.tree / "ir" / place, *wanted)
        files = [b.tree / "ir" / place] if place.endswith(".ll") else sorted((b.tree / "ir" / place).glob("*.ll"))
        lines = [line for f in files for line in f.read_text().splitlines() if line.startswith(("declare ", "define "))]
        # And without any one of them it says so.
        for name in wanted:
            short.write_text("\n".join(line for line in lines if f"@{name}(" not in line) + "\n")
            asked(b, f"lacks ['{name}']", "abi", b.tree / "ir.txt", short, *wanted); count += 1
    return f"{len(sides)} places with {sum(map(len, sides.values()))} functions as in the table, compiled at the level of the build. {count} refused"


def endings(b):
    """killed while a call hangs, stdout that fails, and what a reader makes of it"""
    data = sample(CANONICAL)
    def until(run, p, count):
        end = time.monotonic() + 10
        while sum(not l.startswith("  ") for l in run.lines()) < count + 1:
            need(time.monotonic() < end and p.poll() is None, "never got to the hang")
            time.sleep(0.002)
    hangs = (1, 10, LOAD, ALLOCATE, LOOK, LAUNCH, WAIT, READ + 1, RELEASE, CALLS)
    for at in hangs:
        def kill(run, p):
            run.feed(p, data); until(run, p, at); p.send_signal(signal.SIGTERM); time.sleep(0.02)
            need(p.poll() is None, "SIGTERM cut a call short"); p.kill()
        run = Run(b, "worker", 1, b.image, env={"FAKE_CUDA_FAULT": f"{at} hang 0"}, act=kill)
        need(run.status == -signal.SIGKILL and not run.stdout, f"hang {at}: status {run.status}, {len(run.stdout)} bytes")
    # A release hangs after a fault, which was told before. The second one is itself a release.
    for plan, at, step in ((f"{LOOK + 1} refuse 1;{LOOK + 3} hang 0", LOOK + 3, "Write Output"), (f"{RELEASE} refuse 1;{RELEASE + 1} hang 0", RELEASE + 1, "Free Output")):
        def kill(run, p): run.feed(p, data); until(run, p, at); p.kill()
        run = Run(b, "worker", 1, b.image, env={"FAKE_CUDA_FAULT": plan}, act=kill)
        need(run.stderr == "failing: " + shown(step, "Cause.Driver { 0: 1 }") + "\n" and not run.stdout, f"hang after a fault: {run.stderr}")
    # SIGINT from outside, while the kernel is being worked out. It ends in order, like SIGTERM in the other groups.
    long = sample(4094)
    def interrupt(run, p): run.feed(p, long); until(run, p, WAIT); p.send_signal(signal.SIGINT)
    run = Run(b, "worker", 1, b.image, 4094, act=interrupt)
    rules(run, long)
    need(run.status == 3 and "cause: Cause.Stopped }" in run.stderr and run.log[-1].endswith("context=0 module=0 memory=0"), f"SIGINT: status {run.status}")
    # Before the whole request is there, a signal simply ends the process. It has made no call.
    def early(run, p): until(run, p, 0); p.stdin.write(data[:100]); p.stdin.flush(); p.terminate()
    run = Run(b, "worker", 1, b.image, act=early, stdin=b"")
    need(run.status == -signal.SIGTERM and run.log == ["loaded"] and not run.stdout, f"SIGTERM before the request: status {run.status}, {run.log}")
    with open("/dev/full", "wb") as full: run = Run(b, "worker", 1, b.image, stdin=data, stdout=full)
    need(run.status == 1 and run.log[-1] == f"exit calls={CALLS} context=0 module=0 memory=0", f"a full disk: status {run.status}")
    many, part = sample(1000), []
    def leave(run, p): run.feed(p, many); part.append(os.read(p.stdout.fileno(), 5000)); p.stdout.close(); p.stdout = None
    run = Run(b, "worker", 1, b.image, 1000, act=leave)
    need(run.status == 1 and run.log[-1] == f"exit calls={CALLS} context=0 module=0 memory=0", f"a reader that leaves: status {run.status}")
    need(accept(part[0], 1) is None and accept(part[0], 0) is None, "a reader took a part")
    whole = Run(b, "worker", 1, b.image, stdin=data).stdout
    need(accept(whole, 0) == exchanged(data), "a reader refused a whole result")
    for cut in range(len(whole)): need(accept(whole[:cut], 0) is None, f"a reader took {cut} bytes")
    for i in range(0, len(whole), 7): need(accept(whole[:i] + bytes([whole[i] ^ 1]) + whole[i + 1:], 0) is None, f"a reader took byte {i} changed")
    need(accept(whole, 1) is None and accept(whole + b"\0", 0) is None, "a reader took a bad end")
    return f"{len(hangs) + 2} hangs, 2 signals, a full disk, a reader that leaves"


GROUPS = (review, good, faults, table, copies, pairs, answers, places, images, damage, stale, stops, latched, sizes, requests, binaries, signatures, endings)


def main():
    if sys.argv[1] == "--raw": return raw(*sys.argv[2:])
    unknown = set(sys.argv[2:]) - {g.__name__ for g in GROUPS}
    if unknown: sys.exit(f"no such group: {sorted(unknown)}")
    bench, failed_groups = Bench(Path(sys.argv[1]).resolve()), 0
    try:
        for group in GROUPS:
            if sys.argv[2:] and group.__name__ not in sys.argv[2:]: continue
            try: print(f"ok      {group.__name__}: {group.__doc__}: {group(bench)}", flush=True)
            except Wrong as e: failed_groups += 1; print(f"FAILED  {group.__name__}: {e}", flush=True)
    finally: shutil.rmtree(bench.scratch)
    print(f"{bench.runs} processes, {failed_groups} groups failed. CPU simulation only")
    return failed_groups != 0


if __name__ == "__main__": sys.exit(main())
