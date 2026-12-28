"""Try the two-process run against what must happen. Started by `pairrun.sh drill` as PID 1 of an empty namespace.

    drill.py [GROUP...]     all groups by default. `drill.py list` names them

Every attempt starts its own two workers and is checked in two ways: `usual` holds for all of them, whatever was done
to them, and each group adds what its own fault has to lead to. The parent's record is compared with a log that it
never sees: the fake driver's own, with a time for every call.
"""
import contextlib
import json
import os
import re
import resource
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Attempts are kept in memory. The fake driver writes a line for every call, and on a busy disk one line can take a
# second, which looks just like a die that hangs.
LAB, BUILD, OUT, RECORDS = Path("/lab"), Path("/build"), Path("/tmp/drill"), Path("/out/records.jsonl")
sys.path.insert(0, str(LAB))
import parent  # noqa: E402
from parent import SECOND, box, compare, frozen, now, reference, worker  # noqa: E402
from pointwise import ENTRIES, FP32, expected, inputs  # noqa: E402

with open(LAB / "frozen/pointwise.sha256") as f:
    DIGESTS = {name: digest for digest, name in (line.split() for line in f)}

# The driver calls of one good request, and what the worker calls each step
CALLS = [("cuInit", "Step.Init"), ("cuDeviceGet", "Step.Device"),
         *[("cuDeviceGetAttribute", f"Step.Attribute {{ 0: Attribute.{name} }}")
           for name in ("ComputeMajor", "ComputeMinor", "MaxBlockWidth", "MaxThreadsPerBlock")],
         *[("cuDeviceGetAttribute", "Identify")] * 3,
         ("cuCtxCreate_v2", "Step.Context"), ("cuModuleLoadData", "Step.Module"), ("cuModuleGetFunction", "Step.Function"),
         *[("cuMemAlloc_v2", f"Step.Allocate {{ 0: Role.{role} }}") for role in ("Q", "X", "Out")],
         *[("cuMemcpyHtoD_v2", f"Step.CopyIn {{ 0: Role.{role} }}") for role in ("Q", "X", "Out")],
         *[("cuMemcpyDtoH_v2", "Compare")] * 3,
         ("cuLaunchKernel", "Step.Launch"), ("cuCtxSynchronize", "Step.Sync"),
         *[("cuMemcpyDtoH_v2", f"Step.CopyOut {{ 0: Role.{role} }}") for role in ("Out", "Out", "Q", "X")],
         *[("cuMemFree_v2", f"Step.Free {{ 0: Role.{role} }}") for role in ("Out", "X", "Q")],
         ("cuModuleUnload", "Step.Unload"), ("cuCtxDestroy_v2", "Step.Destroy")]
LAST_STAGED = 21  # the calls up to here come before READY
LAUNCH, SYNC, FIRST_RELEASE = 22, 23, 28
RELEASES = [name for name, _ in CALLS[FIRST_RELEASE - 1:]]
FATAL = (700, 702, 714, 715, 716, 717, 718, 719, 911)  # after these CUDA wants a new process
CLEAN = "context=0 module=0 memory=0"

tally, attempts, log = OrderedDict(), 0, None


def check(ok, what):
    passed, total = tally.get(group, (0, 0))
    tally[group] = (passed + bool(ok), total + 1)
    if not ok:
        print(f"FAIL {group}: {what}", flush=True)
    return ok


class Calls:
    """The fake driver's log of one die."""

    def __init__(self, folder):
        try:
            self.lines = [line.split(" ", 1) for line in Path(folder, "calls").read_text().splitlines()]
        except FileNotFoundError:
            self.lines = []
        self.calls = [(int(at), text) for at, text in self.lines if text.startswith("cu")]
        self.names = [text.split()[0] for _, text in self.calls]
        self.launches = [at for at, text in self.calls if text.startswith("cuLaunchKernel")]
        self.clean = bool(self.lines) and self.lines[-1][1].endswith(CLEAN)
        self.handles = set(re.findall(r"(?:context|module|function)=(0x[0-9a-f]+)", " ".join(text for _, text in self.calls)))


def others():
    """Every process here but this one. What a killed box leaves behind is this one's to wait for."""
    try:
        while os.waitpid(-1, os.WNOHANG)[0]:
            pass
    except ChildProcessError:
        pass
    return [int(name) for name in os.listdir("/proc") if name.isdigit() and name != "1"]


def command_line(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as file:
            return file.read()
    except OSError:  # gone meanwhile
        return b""


def alone(patience=1):
    end = time.monotonic() + patience
    while (left := others()) and time.monotonic() < end:
        time.sleep(0.002)
    return not left


def fresh():
    """Whatever a request left behind has been told by then, and is not to be in the way of the next one."""
    while left := others():
        for pid in left:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        time.sleep(0.002)


def usual(name, record, logs, folder, entry):
    """What holds for every attempt."""
    events = record["events"]
    at = {}
    for event in events:
        at.setdefault(event["event"], []).append(event["t"])
    published = record["verdict"] == "published"
    result = folder / "joined.f32"
    check(alone(), f"{name}: processes left {others()}")
    check(published == result.exists() == (len(at.get("published", [])) == 1) == (record["result"] is not None),
          f"{name}: {record['verdict']}, but the file says otherwise")
    check(not list(folder.glob(".*")), f"{name}: a part is left")
    if published and entry:
        check(parent.hashlib.sha256(result.read_bytes()).hexdigest() == DIGESTS[entry], f"{name}: wrong digest")
    check(published == (record["first"] is None), f"{name}: first fault {record['first']}")
    check((record["moved"], record["untidy"], record["error"], "nobody listens" in at) == (False, [], None, False), f"{name}: {record['untidy']} {record['error']}")
    if not published:
        first, later = record["first"], record["later"]
        check(all(first["t"] <= fault["t"] for fault in later), f"{name}: an earlier fault came second")
        check(first["t"] == record["until"] if record["verdict"] == "late" else first["t"] < record["until"], f"{name}: {record['verdict']}, {(first['t'] - record['until']) / 1e6:+.1f} ms from the deadline")
    given = [side["go"] for side in record["dies"]]
    check(record["go"] == ("none", "partial", "both")[sum(given)] and given.count(True) == len(at.get("ordered", [])) and all(ok or not one.launches for ok, one in zip(given, logs)),
          f"{name}: GO {record['go']} {given}")
    for fault in ([record["first"]] if published is False and record["first"]["die"] is not None else []) + record["later"]:
        check(events[0]["t"] <= fault["t"] <= events[-1]["t"], f"{name}: a fault outside of the request, {fault}")
    for ready in (e for e in events if e["event"] == "ready"):
        staged = [t for t, _ in logs[ready["die"]].calls[:LAST_STAGED]]
        check(ready["said"] <= ready["t"] and (not staged or staged[-1] < ready["said"]), f"{name}: READY has a wrong time")
    launches = [t for one in logs for t in one.launches]
    check(all(len(one.launches) <= 1 for one in logs), f"{name}: launched twice")
    check(all(one.launches or "cuCtxSynchronize" not in one.names for one in logs), f"{name}: waited for a kernel that was never launched")
    check(not launches or "go" in at and min(launches) > max(at["go"] + at["ready"]) and len(at["ready"]) == 2,
          f"{name}: a kernel before GO")
    check(record["simulated"] is True, f"{name}: not marked as simulated")
    check(all(f"cuDeviceGet ordinal={die}" in [text for _, text in one.calls] or len(one.calls) < 2 for die, one in enumerate(logs)),
          f"{name}: another ordinal")


def attempt(name, entry="dequant", limit=3.0, env=({}, {}), stop_at=None, commands=None, tap=None, request=None, fake=None, image=None, before=None, planner=None, pipe=None):
    """One request. `env` holds the fake driver's settings for each die. `stop_at` (event, count) asks for a stop then, and
    with a third part as many seconds later, while the parent sleeps. `tap` comes after that. `pipe` is a stop of the caller's."""
    global attempts
    attempts += 1
    fresh()
    folder = OUT / f"{attempts:04}"
    traces = [folder / f"die{die}" for die in (0, 1)]
    for trace in traces:
        trace.mkdir(parents=True)
    if before:
        before(folder)
    results = folder / "result"
    results.mkdir(exist_ok=True)
    stop, told = pipe or os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    seen = []

    def watch(event):
        seen.append(event["event"])
        if stop_at and event["event"] == stop_at[0] and seen.count(stop_at[0]) == stop_at[1]:
            time.sleep(sum(stop_at[2:]))
            os.write(told, b"x")
        if tap:
            tap(event, results)

    command = [(commands or {}).get(die) or worker(die, traces[die], fake=(fake or {}).get(die, BUILD / "fake/libcuda.so.1"),
                                                   image=(image or {}).get(die), entry=(request or {}).get("entry", entry) if entry or request else None,
                                                   env=[(f"FAKE_CUDA_{key}", value) for key, value in env[die].items()])
               for die in (0, 1)]
    record = parent.Run(request or frozen(entry), round(limit * SECOND), results, command, stop, watch, planner).go()
    os.close(stop)
    os.close(told)
    logs = [Calls(trace) for trace in traces]
    usual(name, record, logs, results, None if request else entry)
    log.write(json.dumps({"group": group, "case": name, "record": record, "calls": [one.lines for one in logs]}) + "\n")
    return record, logs


def on(die, **settings):
    return [settings if die == other else {} for other in (0, 1)]


def after(die):
    """How often each die has launched once this one failed after GO. Die 0 can fail before die 1 gets its GO, and then
    die 1 gets none."""
    return [1, None if die == 0 else 1]


def refused(name, record, logs, step, cause=None, die=None, launches=None):
    first = record["first"] or {}
    check(record["verdict"] == "refused" and first.get("step") == step and first.get("die") == die
          and (cause is None or cause in first.get("cause", "")), f"{name}: {record['verdict']} {first}, wanted {step} {cause} on {die}")
    if launches is not None:
        check(all(wanted in (None, len(one.launches)) for wanted, one in zip(launches, logs)), f"{name}: launches {[len(one.launches) for one in logs]}, wanted {launches}")


def event(record, name, die=None):
    return next((e for e in record["events"] if e["event"] == name and die in (None, e.get("die"))), None)


# --- Groups

def publish():
    """All four kernels, call by call."""
    for entry in ENTRIES:
        record, logs = attempt(entry, entry)
        if not check(record["verdict"] == "published", f"{entry}: {record['first']}"):
            continue
        for die, one in enumerate(logs):
            lanes = (257, 256)[die]
            check(one.names == [name for name, _ in CALLS], f"{entry} die {die}: calls {one.names}")
            check(one.clean and record["dies"][die]["exit"] == 0, f"{entry} die {die}: not clean, {one.lines[-1:]}")
            launch = [text for _, text in one.calls if text.startswith("cuLaunchKernel")][0]
            check(f"grid=1,1,1 block={lanes},1,1 shared=0 stream=0 extra=0 " in launch and " scale=0x3f000000 " in launch, launch)
            check(record["dies"][die]["ready"]["checked"] == 9 * lanes + 6 * 256, f"{entry} die {die}: {record['dies'][die]['ready']}")
        compared = event(record, "compared")
        check((compared["lanes"], compared["bits"], compared["wrong_bits"]) == (513, 16416, 0), f"{entry}: {compared}")
        check((compared["bytes"], compared["replaced"]) == (2052, 2052), f"{entry}: {compared}")
    q, _, x = inputs()
    check((frozen("offset")["q"], frozen("offset")["x"], frozen("offset")["scale"]) == (q.hex(), x.hex(), 0x3f000000), "the frozen request is not the oracle's")


def once():
    """One result for one place. What is there already stays."""
    def pair(name, tap=None):
        folder = OUT / name
        for part in ("die0", "die1", "result"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        commands = [worker(die, folder / f"die{die}", entry="offset") for die in (0, 1)]
        record = parent.Run(frozen("offset"), 3 * SECOND, folder / "result", commands, tap=tap and (lambda e: tap(e, folder / "result"))).go()
        return record, folder / "result/joined.f32", [len(Calls(folder / f"die{die}").calls) for die in (0, 1)]

    first, result, calls = pair("once")
    kept = result.read_bytes()
    second, _, again = pair("once")
    check(first["verdict"] == "published" and second["verdict"] == "refused" and second["first"]["cause"] == "there is a result already",
          f"a second run: {second['first']}")
    check(result.read_bytes() == kept and calls == again == [32, 32], "a second run touched the result or called the driver")
    check(first["run"] != second["run"], "two runs with one number")
    for moment in ("done", "compared"):
        def theirs(event, folder):
            if event["event"] == moment:
                (folder / "joined.f32").write_bytes(b"theirs")
        record, result, _ = pair(f"race-{moment}", theirs)
        check(record["verdict"] == "refused" and record["first"]["step"] == "Publish" and record["result"] is None
              and result.read_bytes() == b"theirs" and len(os.listdir(result.parent)) == 1, f"somebody else's file at {moment}: {record['first']}")


def twins():
    """Equal handles mean nothing across two processes. Equal PCI addresses mean one die."""
    for name, env, distinct_handles, distinct_dies in (
            ("equal handles, two dies", ({}, {}), False, True),
            ("other handles, two dies", ({}, {"SALT": "9"}), True, True),
            ("equal handles, one die", ({"PCI": "0 5 0"}, {"PCI": "0 5 0"}), False, False),
            ("other handles, one die", ({"PCI": "0 6 0", "SALT": "9"}, {"PCI": "0 6 0"}), True, False),
            ("only the domain differs", ({"PCI": "0 5 0"}, {"PCI": "1 5 0"}), False, True),
            ("only the device differs", ({"PCI": "0 5 0"}, {"PCI": "0 5 1"}), False, True)):
        record, logs = attempt(name, env=env)
        check(len(logs[0].handles) >= 2 and (logs[0].handles == logs[1].handles) == (not distinct_handles)
              and bool(logs[0].handles & logs[1].handles) == (not distinct_handles), f"{name}: handles {logs[0].handles} {logs[1].handles}")
        text = json.dumps(record)
        check(not any(handle in text or str(int(handle, 16)) in text for one in logs for handle in one.handles), f"{name}: a handle left its worker")
        if distinct_dies:
            check(record["verdict"] == "published", f"{name}: {record['first']}")
        else:
            refused(name, record, logs, "Barrier", "both ordinals are the die at", launches=[0, 0])
            check(all(one.clean for one in logs) and not event(record, "go"), f"{name}: not clean, or GO")


def faults():
    """Each driver call on each die fails, before or after it did its work."""
    takes, gives = {10, 11, 13, 14, 15}, {28, 29, 30, 31, 32}
    for die in (0, 1):
        for number, (call, step) in enumerate(CALLS, 1):
            for mode, code in (("refuse", 800 + number), ("late", 600 + number)):
                name = f"die {die} {mode} at {number} {call}"
                record, logs = attempt(name, env=on(die, FAULT=f"{number} {mode} {code}"))
                refused(name, record, logs, step, str(code), die)
                bad, good, side = logs[die], logs[1 - die], record["dies"][die]
                early = number <= LAST_STAGED
                check(bool(event(record, "go")) != early and len(good.launches) in ([0] if early else [0, 1] if die == 0 else [1]), f"{name}: the other die launched {len(good.launches)}")
                check(good.clean and not any(d["killed"] for d in record["dies"]) and record["dies"][1 - die]["exit"] == (0 if good.launches else 3),
                      f"{name}: the other die {record['dies'][1 - die]}")
                check(side["exit"] == 3 and side["cleanup"] and side["cleanup"]["quarantined"] == (number in takes | gives | {SYNC}), f"{name}: {side}")
                kept = number == SYNC or number in takes and mode == "late" or number in gives and mode == "refuse"
                check(bad.clean != kept, f"{name}: left {bad.lines[-1:]}")


def fatal():
    """The driver says that the process is done for, at each step before the launch. Everything is given back once all the same."""
    held = {2: 0, 6: 0, 7: 0, 8: 0, 9: 0, 12: 2}  # after the copies in, all five
    for number in (2, 6, 7, 8, 9, 12, 16, 18, 19, 20, 21):
        for code in FATAL if number in (8, 20) else (700, 719):
            name = f"{code} at {number} {CALLS[number - 1][0]}"
            record, logs = attempt(name, env=on(1, FAULT=f"{number} refuse {code}"))
            refused(name, record, logs, CALLS[number - 1][1], str(code), 1, [0, 0])
            check(record["dies"][1]["cleanup"] == {"cleanup": [], "quarantined": True}, f"{name}: {record['dies'][1]['cleanup']}")
            check(logs[1].names[number:] == RELEASES[5 - held.get(number, 5):] and logs[1].clean, f"{name}: then {logs[1].names[number:]}")
    for number in (8, 20):  # an error that says nothing about the process
        for code in (1, 101, 999):
            record, logs = attempt(f"{code} at {number}", env=on(1, FAULT=f"{number} refuse {code}"))
            check(record["dies"][1]["cleanup"] == {"cleanup": [], "quarantined": False} and logs[1].clean, f"{code} at {number}: {record['dies'][1]['cleanup']}")


def veto():
    """A kernel that is held back leaves nothing to wait for. One that was launched, or may have been, does."""
    record, logs = attempt("the other die fails", env=on(0, FAULT="10 refuse 801"))
    check(logs[1].names == [name for name, _ in CALLS[:LAST_STAGED]] + RELEASES, f"held back: then {logs[1].names[LAST_STAGED:]}")
    record, logs = attempt("held back, and a release fails", env=[{"FAULT": "22 refuse 805"}] * 2, stop_at=("ready", 2))
    for side, one in zip(record["dies"], logs):
        check(one.names[LAST_STAGED:] == RELEASES and side["cleanup"] and side["cleanup"]["quarantined"] and len(side["cleanup"]["cleanup"]) == 1
              and "805" in side["cleanup"]["cleanup"][0], f"held back: {side['cleanup']}, then {one.names[LAST_STAGED:]}")
    for name, fault, kept in (("refused", "22 refuse 804", False), ("late", "22 late 804", False), ("refused, and the wait fails", "22 refuse 804;23 refuse 805", True),
                              ("done, and the wait fails", "23 refuse 719", True), ("fatal", "22 refuse 719", False)):
        record, logs = attempt(f"launch {name}", env=on(1, FAULT=fault))
        check(logs[1].names[LAUNCH - 1:] == ["cuLaunchKernel", "cuCtxSynchronize"] + ([] if kept else RELEASES) and logs[1].clean != kept
              and (record["dies"][1]["cleanup"] or {}).get("quarantined") == ("719" in fault or kept), f"launch {name}: {record['dies'][1]['cleanup']}, then {logs[1].names[LAUNCH - 1:]}")


def hollow():
    """Each call claims success and does nothing. Only a release that lies cannot be noticed by a caller."""
    for die in (0, 1):
        for number, (call, step) in enumerate(CALLS, 1):
            name = f"die {die} hollow at {number} {call}"
            record, logs = attempt(name, env=on(die, FAULT=f"{number} hollow 0"))
            if number >= FIRST_RELEASE:
                check(record["verdict"] == "published", f"{name}: {record['first']}")
                continue
            check(record["verdict"] == "refused" and record["first"]["die"] == die, f"{name}: {record['first']}")
            if number <= LAST_STAGED:
                check(not any(one.launches for one in logs) and not event(record, "go"), f"{name}: launched")


def barrier():
    """A quick die waits for a slow one, and then both really run at once."""
    for die in (0, 1):
        for number in (1, 10, 18, 21):
            name = f"die {die} slow at {number}"
            record, logs = attempt(name, env=on(die, FAULT=f"{number} slow 150"))
            quick, slow = event(record, "ready", 1 - die), event(record, "ready", die)
            check(record["verdict"] == "published" and slow["said"] - quick["said"] > SECOND // 20, f"{name}: not slow, {record['first']}")
            check(logs[1 - die].launches[0] > slow["said"], f"{name}: the quick die did not wait")
    record, logs = attempt("both kernels take 400 ms", env=[{"FAULT": "23 slow 400"}] * 2)
    spans = [(one.launches[0], one.calls[23][0]) for one in logs]
    check(record["verdict"] == "published" and all(end - start >= 2 * SECOND // 5 for start, end in spans)
          and min(end for _, end in spans) - max(start for start, _ in spans) > SECOND // 10, f"no overlap {spans}")


def solo():
    """One worker alone, with the drill as its parent. No order but the right one starts a kernel."""
    folder = OUT / "solo"
    folder.mkdir()
    done = subprocess.run([*box(BUILD / "plan"), "split"], input=json.dumps(frozen("dequant")).encode() + b"\n", env={}, capture_output=True)
    halves = [json.loads(line) for line in done.stdout.splitlines()]
    run, blank = "ab" * 16, parent.unlike(reference(frozen("dequant")))[4 * 257:].hex()
    go = {"kind": "GO", "run": run, "die": 1}
    for number, (name, left, wait, order, wanted) in enumerate((
            ("GO", 3, 0, go, None),
            ("GO after the deadline", 0.3, 0.35, go, "too late to start"),
            ("GO with a deadline of its own", 0.3, 0.35, go | {"until": now() + 60 * SECOND}, "malformed order"),
            ("ABORT", 3, 0, go | {"kind": "ABORT"}, "told to stop"),
            ("no order", 3, 0, None, "the parent is gone"),
            ("GO for another run", 3, 0, go | {"run": "cd" * 16}, "an order for another run"),
            ("GO for the other die", 3, 0, go | {"die": 0}, "an order for another run"),
            ("GO in small letters", 3, 0, go | {"kind": "go"}, "told to stop"),
            ("GO and something else", 3, 0, go | {"now": 1}, "malformed order"),
            ("READY sent back", 3, 0, {"kind": "READY"}, "malformed order"))):
        trace = folder / str(number)
        trace.mkdir()
        process = subprocess.Popen(worker(1, trace, entry="dequant"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}, bufsize=0)
        process.stdin.write(json.dumps({"kind": "PREPARE", "run": run, "until": now() + round(left * SECOND), "blank": blank, "half": halves[1]}).encode() + b"\n")
        with process.stdout as said:
            ready = json.loads(said.readline())
            time.sleep(wait)
            before = Calls(trace)
            if order:
                process.stdin.write(json.dumps(order).encode() + b"\n")
            process.stdin.close()
            rest = [json.loads(line) for line in said.read().splitlines()]
        status, after = process.wait(), Calls(trace)
        check(ready["kind"] == "READY" and not before.launches and len(before.calls) == LAST_STAGED, f"{name}: {len(before.calls)} calls before an order")
        if wanted:
            check(status == 3 and [line["kind"] for line in rest] == ["TROUBLE", "FAULT"] and rest[0]["cause"] == wanted, f"{name}: {status} {rest}")
            check(not after.launches and after.clean, f"{name}: launched, or not clean")
        else:
            check(status == 0 and [line["kind"] for line in rest] == ["DONE"] and len(after.launches) == 1 and after.clean, f"{name}: {status} {rest}")
    for name, change in (("another die", {"die": 2}), ("lanes that are not there", {"lanes": 255}), ("another key", {"base": 0}),
                         ("no scale", {"scale": 1 << 32}), ("another entry", {"entry": "swap"}), ("broken hex", {"q": "0" + halves[1]["q"][1:-1] + "g"}),
                         ("a short blank", None), ("no blank", None)):
        trace = folder / name.replace(" ", "-")
        trace.mkdir()
        line = {"kind": "PREPARE", "run": run, "until": now() + SECOND, "blank": blank, "half": halves[1] | (change or {})}
        if name == "a short blank":
            line["blank"] = blank[:-2]
        elif name == "no blank":
            del line["blank"]
        done = subprocess.run(worker(1, trace, entry="dequant"), input=json.dumps(line).encode() + b"\n", env={}, capture_output=True)
        check(done.returncode == 2 and not done.stdout and not Calls(trace).calls, f"PREPARE with {name}: {done.returncode} {done.stdout[:80]}")
    # The reader goes away: before READY, before TROUBLE, and before DONE.
    for name, order, fault, status, launches in (("READY", None, None, 3, 0), ("TROUBLE", go, "26 refuse 801", 3, 1), ("DONE", go, None, 1, 1)):
        trace = folder / f"deaf-{name}"
        trace.mkdir()
        process = subprocess.Popen(worker(1, trace, entry="dequant", env=[("FAKE_CUDA_FAULT", fault)] if fault else []), stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={}, bufsize=0)
        if name == "READY":
            process.stdout.close()
        process.stdin.write(json.dumps({"kind": "PREPARE", "run": run, "until": now() + 3 * SECOND, "blank": blank, "half": halves[1]}).encode() + b"\n")
        if name != "READY":
            process.stdout.readline()
            process.stdout.close()
        if order:
            process.stdin.write(json.dumps(order).encode() + b"\n")
        process.stdin.close()
        code, after = process.wait(), Calls(trace)
        check(code == status and after.clean and len(after.launches) == launches, f"nobody reads {name}: status {code}, {after.lines[-1:]}")
    check(alone(), "processes left")


def hang():
    """Each driver call on each die never returns. The other die finishes, and the deadline ends it."""
    limit, longest = 0.4, 0
    for die in (0, 1):
        for number, (call, _) in enumerate(CALLS, 1):
            name = f"die {die} hangs at {number} {call}"
            record, logs = attempt(name, limit=limit, env=on(die, FAULT=f"{number} hang 0"))
            early, other = number <= LAST_STAGED, record["dies"][1 - die]
            first = record["first"] or {}
            check(record["verdict"] == "late" and first["step"] == ("Prepare" if early else "Run") and first["waiting"] == [die], f"{name}: {record['verdict']} {first}")
            check([d["killed"] for d in record["dies"]] == [die == 0, die == 1], f"{name}: killed {[d['killed'] for d in record['dies']]}")
            check(logs[1 - die].clean and other["exit"] == (3 if early else 0) and other["done"] != early, f"{name}: the other die {other}")
            check(len(logs[1 - die].launches) == (not early), f"{name}: the other die launched {len(logs[1 - die].launches)}")
            if not early:
                check(event(record, "done", 1 - die)["t"] < record["until"], f"{name}: the other die was held up")
            over = record["events"][-1]["t"] - record["until"]
            longest = max(longest, over)
            check(over < parent.GRACE + parent.SLACK, f"{name}: over {over / 1e6:.0f} ms after the deadline")
            check(len(logs[die].calls) == number, f"{name}: {len(logs[die].calls)} calls")
    print(f"  everything was over at most {longest / 1e6:.0f} ms after the deadline")


def late():
    """A deadline at each stage. Nothing starts after it, and a result that comes after it is not one."""
    for limit in (1e-9, 0.001, 0.004, 0.008):
        record, logs = attempt(f"limit {limit * 1000:g} ms", limit=limit)
        check(record["verdict"] == "late", f"limit {limit}: {record['verdict']} {record['first']}")
        check(all(t < record["until"] for one in logs for t in one.launches), f"limit {limit}: a launch after the deadline")
    record, logs = attempt("staged too late", limit=0.3, env=on(1, FAULT="18 slow 350"))
    check(record["verdict"] == "late" and not any(one.launches for one in logs) and all(one.clean for one in logs), f"staged too late: {record['first']}")
    for die in (0, 1):
        record, logs = attempt(f"die {die} finished too late", limit=0.3, env=on(die, FAULT="23 slow 350"))
        check(record["verdict"] == "late" and event(record, "discarded", die) and event(record, "done", 1 - die) and all(one.clean for one in logs),
              f"finished too late: {record['first']}, {[e['event'] for e in record['events']]}")
    # What is left of a box that is killed while it starts, but every time: its child, with the pipes open.
    half_started = ["/usr/bin/python3", "-IBS", "-c", "import os, time\nif os.fork() == 0: os.setsid()\ntime.sleep(60)"]
    for die in (0, 1):
        record, logs = attempt(f"die {die} half started", limit=0.4, commands={die: half_started})
        check(record["verdict"] == "late" and record["first"]["step"] == "Prepare" and record["first"]["waiting"] == [die], f"half started: {record['verdict']} {record['first']}")
    whole = parent.box
    try:
        record, _ = attempt("the planner half started", limit=0.2, tap=lambda e, _: e["event"] == "armed" and setattr(parent, "box", lambda program: half_started))
    finally:
        parent.box = whole
    check(record["verdict"] == "late" and record["first"]["step"] == "Split" and not record["dies"], f"the planner half started: {record['verdict']} {record['first']}")
    # A planner that cannot be killed. The record has to name it.
    fresh()
    kill, parent.Child.kill = parent.Child.kill, lambda _: None
    folder = OUT / "unkillable"
    folder.mkdir()
    try:
        record = parent.Run(frozen("offset"), SECOND // 10, folder, [["/bin/false"]] * 2, planner=["/usr/bin/python3", "-IBS", "-c", "import time; time.sleep(60)"]).go()
    finally:
        parent.Child.kill = kill
    fresh()
    check(record["verdict"] == "stuck" and event(record, "over")["stuck"] == ["planner"], f"a planner that cannot be killed: {record['verdict']}, {event(record, 'over')}")
    for moment, step in (("go", "Barrier"), ("compared", "Publish")):
        began = now()

        def dawdle(event, _):
            if event["event"] == moment:
                time.sleep(max(0, began + round(0.65 * SECOND) - now()) / SECOND)

        record, logs = attempt(f"the deadline passes at {moment}", limit=0.6, tap=dawdle)
        check(record["verdict"] == "late" and record["first"]["step"] == step and record["first"]["t"] == record["until"], f"the deadline passes at {moment}: {record['first']}")
        check(moment == "compared" or not any(one.launches for one in logs) and not any(side["go"] for side in record["dies"]) and all(one.clean for one in logs),
              f"the deadline passes at {moment}: {[one.launches for one in logs]}")
    for die in (0, 1):
        # The worker notices the deadline too. The parent wakes up later than that, to both at once.
        record, logs = attempt(f"die {die} finds it too late", limit=0.4, commands={die: liar("finds it too late")},
                               tap=lambda e, _: e["event"] == "ordered" and e["die"] == 1 and time.sleep(0.5))
        check(record["verdict"] == "late" and record["first"]["cause"] == "deadline" and [f["cause"] for f in record["later"]] == ["too late to start"],
              f"die {die} finds it too late: {record['verdict']} {record['first']}, later {record['later']}")


def stop():
    """A stop after every event of a good run."""
    moments = [("armed", 1), ("split", 1), ("started", 1), ("started", 2), ("prepare", 1), ("ready", 1), ("ready", 2), ("go", 1), ("ordered", 1), ("ordered", 2), ("done", 1), ("done", 2),
               ("exit", 1), ("exit", 2), ("compared", 1)]
    for moment in moments:
        name = f"stop at {moment[0]} {moment[1]}"
        record, logs = attempt(name, stop_at=moment)
        check(record["verdict"] == "stopped", f"{name}: {record['verdict']}")
        ordered = moments.index(moment) - moments.index(("go", 1))  # how many dies have GO by then
        if ordered < 2:
            check([len(one.launches) for one in logs] == [int(ordered == 1), 0]
                  and [side["go"] for side in record["dies"]] == [ordered == 1, False][:len(record["dies"])], f"{name}: launched")
        check(all(one.clean or not one.lines for one in logs), f"{name}: not clean")
    record, _ = attempt("stop after it is published", stop_at=("published", 1))
    check(record["verdict"] == "published", "a stop that came after the result")
    # A planner that takes its time. The stop arrives while the parent waits for it.
    whole = parent.box
    for verb, moment in (("split", "armed"), ("join", "exit")):  # what the planner is asked for, and the event before
        folder = OUT / f"dream-{verb}"
        for part in ("die0", "die1", "result"):
            (folder / part).mkdir(parents=True)
        commands = [worker(die, folder / f"die{die}", entry="offset") for die in (0, 1)]
        stop, told = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
        timers = []

        def dream(event):
            if event["event"] == moment:
                parent.box = lambda program: ["/usr/bin/python3", "-IBS", "-c", "import time; time.sleep(5)"]
                timers.append((event["t"], threading.Timer(0.15, os.write, (told, b"x"))))
                timers[-1][1].start()

        try:
            record = parent.Run(frozen("offset"), 3 * SECOND, folder / "result", commands, stop, dream).go()
        finally:
            parent.box = whole
        for _, timer in timers:
            timer.join()
        os.close(stop)
        os.close(told)
        over = record["events"][-1]["t"] - timers[-1][0]
        check(record["verdict"] == "stopped" and record["first"]["step"] == verb.capitalize() and over < SECOND and alone(), f"stop during {verb}: {record['first']} after {over / 1e6:.0f} ms")


def order():
    """What happened first counts, even if the parent slept through all of it."""
    nap = lambda name, seconds: lambda e, _: e["event"] == name and time.sleep(seconds)
    record, _ = attempt("the deadline, then a stop", limit=0.3, stop_at=("go", 1, 0.35))
    check(record["verdict"] == "late" and record["first"]["step"] == "Barrier", f"the deadline, then a stop: {record['verdict']} {record['first']}")
    record, _ = attempt("a stop, then the deadline", limit=0.4, stop_at=("go", 1), tap=nap("go", 0.45))
    told = event(record, "go")["t"]
    check(record["verdict"] == "stopped" and record["first"]["t"] - told < SECOND // 20, f"a stop, then the deadline: {record['verdict']} {record['first']}, told at {told}")
    for die in (0, 1):
        name = f"the deadline, then die {die} finds it too late, then a stop"
        record, _ = attempt(name, limit=0.4, commands={die: liar("finds it too late")}, stop_at=("ordered", 2, 0.5))
        check(record["verdict"] == "late" and [f["cause"] for f in record["later"]] == ["too late to start"], f"{name}: {record['verdict']} {record['first']}, later {record['later']}")
        name = f"die {die} is wrong, and that shows after the deadline"
        record, _ = attempt(name, limit=0.5, commands={die: liar("wrong")}, tap=nap("compared", 0.55))
        check(record["verdict"] == "late" and "wrong bits" in record["later"][0]["cause"], f"{name}: {record['verdict']} {record['first']}")
        name = f"a stop, then a fault on die {die}"
        record, _ = attempt(name, env=on(die, FAULT="10 slow 100;11 refuse 801"), stop_at=("prepare", 1), tap=nap("prepare", 0.35))
        check(record["verdict"] == "stopped" and "801" in record["later"][0]["cause"], f"{name}: {record['verdict']} {record['first']}, later {record['later']}")
        name = f"a fault on die {die}, then a stop"
        record, logs = attempt(name, env=on(die, FAULT="10 refuse 801"), stop_at=("prepare", 1, 0.35))
        refused(name, record, logs, "Step.Context", "801", die, [0, 0])
        for seconds in (0, 0.5):
            name = f"die {die} ends, then the other has a fault, and somebody holds the pipes{', all in the parent\'s sleep' if seconds else ''}"
            record, logs = attempt(name, commands={die: unboxed("ends, held")}, env=on(1 - die, FAULT="10 slow 250;11 refuse 801"), tap=nap("prepare", seconds))
            refused(name, record, logs, "Exit", "status 3 without DONE", die, [0, 0])
            check(record["first"]["t"] < event(record, "prepare")["t"] + SECOND // 5, f"{name}: dated {(record['first']['t'] - event(record, 'prepare')['t']) / 1e6:.0f} ms after PREPARE")
        name = f"die {die} dates DONE before its GO"
        record, logs = attempt(name, commands={die: liar("done before GO")})
        refused(name, record, logs, "Protocol", "DONE with an impossible time", die)
        name = f"die {die} dates its trouble before its GO"
        record, logs = attempt(name, commands={die: liar("trouble from before")}, env=on(1 - die, FAULT="23 refuse 804"))
        refused(name, record, logs, "Step.Sync", "804", 1 - die, after(1 - die) if die else None)


@contextlib.contextmanager
def just_before(what, die, act):
    """Something happens to a worker right before the parent calls `what`, a method of its Side, for the first time."""
    whole, done = getattr(parent.Side, what), []

    def late(side, *args):
        if side.die == die and not done:
            done.append(act(side))
        return whole(side, *args)
    setattr(parent.Side, what, late)
    try:
        yield
    finally:
        setattr(parent.Side, what, whole)


def ready():
    """GO only while both can use it. What happens between the two GOs leaves one of them alone, and the record says so."""
    for die in (0, 1):
        for mode, step, cause in (("a byte left", "Protocol", "READY before the end of the request"), ("ready, ends, held", "Exit", "status -9 without DONE"),
                                  ("deaf", "Barrier", "gone before GO"), ("mute", "Barrier", "READY was not its last word before GO"),
                                  ("half a line", "Barrier", "READY was not its last word before GO")):
            name = f"die {die}: {mode}"
            # Without a box, since bwrap keeps its ends of the pipes for as long as it runs. The nap lets it get that far.
            record, logs = attempt(name, commands={die: unboxed(mode)}, tap=lambda e, _: e["event"] in ("ready", "go") and time.sleep(0.03))
            refused(name, record, logs, step, cause, die, [0, 0])
            check(record["go"] == "none" and event(record, "over")["t"] - record["first"]["t"] < SECOND, f"{name}: GO {record['go']}")
        name = f"die {die}: killed after DONE, and somebody holds the pipes"
        record, logs = attempt(name, commands={die: unboxed("done, killed, held")})
        refused(name, record, logs, "Exit", "status -9 after DONE", die)

        def speak(side):
            with open(f"/proc/{side.process.pid}/fd/1", "wb", buffering=0) as its:
                its.write(b" ")

        def feed(side):
            os.kill(side.process.pid, signal.SIGSTOP)
            os.waitid(os.P_PID, side.process.pid, os.WSTOPPED | os.WNOWAIT)  # or it could still read this
            os.write(side.stdin, b" ")
        # Nothing but the last look itself can see these. The parent has just taken in all that there was.
        for what, act, cause in (("says more", speak, "READY was not its last word before GO"), ("has not read all", feed, "GO would come before the end of the request")):
            name = f"die {die} {what} right before the last look"
            with just_before("unfit", die, act):
                record, logs = attempt(name, commands={die: unboxed("honest")})
            refused(name, record, logs, "Barrier", cause, die, [0, 0])
        for what, launches in (("unfit", [0, 0]), ("order", [die, 0])):
            name = f"die {die} ends right before {what}, then a stop"
            pipe, dead = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC), []

            def end(side):
                os.kill(side.process.pid, signal.SIGKILL)
                time.sleep(0.03)
                dead.append(now())
                os.write(pipe[1], b"x")
                time.sleep(0.03)
            with just_before(what, die, end):
                record, logs = attempt(name, commands={die: unboxed("honest")}, pipe=pipe)
            refused(name, record, logs, "Barrier", "gone before GO", die, launches)
            check(record["first"]["t"] < dead[0], f"{name}: dated {(record['first']['t'] - dead[0]) / 1e6:.1f} ms after the stop")

    # The write itself fails, right after a last look that saw nothing.
    look, parent.Side.unfit = parent.Side.unfit, lambda _: None
    try:
        record, logs = attempt("die 1 is deaf, and only the GO shows it", commands={1: unboxed("deaf")}, tap=lambda e, _: e["event"] in ("ready", "go") and time.sleep(0.03))
    finally:
        parent.Side.unfit = look
    refused("die 1 is deaf, and only the GO shows it", record, logs, "Barrier", "gone before GO", 1, [1, 0])
    check(record["go"] == "partial", f"die 1 is deaf, and only the GO shows it: {record['go']}")

    def strike(event, _):
        if event["event"] == "ordered" and event["die"] == 0:
            victim, = [pid for pid in others() if b"impostor.py\0honest" in command_line(pid)]
            os.kill(victim, signal.SIGKILL)
            time.sleep(0.02)
    record, logs = attempt("die 1 ends between the two GOs", commands={1: unboxed("honest")}, tap=strike)
    refused("die 1 ends between the two GOs", record, logs, "Exit", "status -9 without DONE", 1, [1, 0])
    check(record["go"] == "partial" and [side["go"] for side in record["dies"]] == [True, False], f"die 1 ends between the two GOs: {record['go']}")


def lone(number, line, go, **env):
    """One worker with its orders already waiting. Returns the last two causes or kinds it said."""
    trace = OUT / f"lone-{number}"
    trace.mkdir()
    done = subprocess.run(worker(1, trace, entry="dequant", env=[(f"FAKE_CUDA_{key}", value) for key, value in env.items()]), input=line + go, env={}, capture_output=True)
    said, seen = [json.loads(one) for one in done.stdout.splitlines()], Calls(trace)
    shutil.rmtree(trace)
    if len(said) < 2: raise RuntimeError(f"job {number}: status {done.returncode}, said {said}, {done.stderr[-600:]}")
    return said[1].get("cause", said[1]["kind"]), seen.clean, len(seen.launches)


def copies():
    """Each byte of the output's whole allocation, guards too, left out of the first copy back or of the second."""
    right = bytes(range(256)) * 64
    near = sum(min((old ^ new).bit_count(), (old ^ new ^ 0xff).bit_count()) < 2 for _ in range(16) for old, new in zip(right, parent.unlike(right)))
    check(not near, f"{near} of {16 * len(right)} bytes before the launch, or their opposites, are the right one or one bit away from it")
    want = reference(frozen("dequant"))[4 * 257:]
    halves = subprocess.run([*box(BUILD / "plan"), "split"], input=json.dumps(frozen("dequant")).encode() + b"\n", env={}, capture_output=True).stdout.splitlines()
    run, size = "ab" * 16, 512 + len(want)
    line = json.dumps({"kind": "PREPARE", "run": run, "until": now() + 600 * SECOND, "blank": parent.unlike(want).hex(), "half": json.loads(halves[1])}).encode() + b"\n"
    go = json.dumps({"kind": "GO", "run": run, "die": 1}).encode() + b"\n"
    gaps = [(call, start, count) for call in (24, 25) for start, count in [(at, 1) for at in range(size)] + [(0, 256), (size - 256, 256), (256, len(want)), (0, size)]]
    with ThreadPoolExecutor(6) as pool:
        found = list(pool.map(lambda job: lone(job[0], line, go, SHORT=" ".join(map(str, job[1]))), enumerate(gaps)))
    wrong = [(gap, one) for gap, one in zip(gaps, found) if one != ("a copy came back short", True, 1)]
    for call in (24, 25):
        missed = [(gap[1], gap[2], one) for gap, one in wrong if gap[0] == call]
        check(not missed, f"copy {call}: {len(missed)} of {len(gaps) // 2} gaps not noticed, {missed[:2]}")
    check(lone("whole", line, go) == ("DONE", True, 1), "without a gap: refused")
    check(alone(), f"processes left {others()}")


def ends():
    """The end of a request, while everything around it fails. The record agrees with the directory every time."""
    def pair(name, tap=None, entry="offset"):
        fresh()
        folder = OUT / f"ends-{name}"
        for part in ("die0", "die1", "result"):
            (folder / part).mkdir(parents=True)
        made = parent.Run(frozen(entry), 3 * SECOND, folder / "result", [worker(die, folder / f"die{die}", entry=entry) for die in (0, 1)], tap=tap and (lambda e: tap(e, folder / "result")))
        with contextlib.suppress(BaseException):  # the record has to say it all, whatever comes out of there
            made.go()
        there, record = sorted(os.listdir(folder / "result")), made.record or {"verdict": "no record", "first": None, "result": None}
        check(there == (["joined.f32"] if record["verdict"] == "published" else []) and bool(record["result"]) == bool(there), f"{name}: {record['verdict']}, but {there}")
        check(alone() and len(os.listdir("/proc/self/fd")) == before and parent.subreaper() == 0, f"{name}: {others()} left, {len(os.listdir('/proc/self/fd'))} files open, {before} before")
        return record, folder

    before = len(os.listdir("/proc/self/fd"))
    for moment in ("split", "started", "prepare", "ready", "go", "ordered", "done", "exit", "compared", "published", "over"):
        for what in (OSError, KeyboardInterrupt):
            def fail(event, _):
                if event["event"] == moment:
                    raise what("made up")
            record, _ = pair(f"{moment}-{what.__name__}", fail)
            check(record["verdict"] == ("published" if what is OSError or moment in ("published", "over") else "stopped"), f"{what.__name__} from whoever listens, at {moment}: {record['verdict']}")
    limits = resource.getrlimit(resource.RLIMIT_FSIZE)
    record, _ = pair("full", lambda e, _: e["event"] == "compared" and resource.setrlimit(resource.RLIMIT_FSIZE, (100, limits[1])))
    resource.setrlimit(resource.RLIMIT_FSIZE, limits)
    check(record["verdict"] == "refused" and record["first"]["step"] == "Publish" and "File too large" in record["first"]["cause"], f"no room for the result: {record['first']}")
    link = os.link
    for what in (OSError, KeyboardInterrupt):
        def late(*args, **kwargs):
            link(*args, **kwargs)
            raise what("made up")
        os.link = late
        try:
            record, _ = pair(f"link-{what.__name__}")
        finally:
            os.link = link
        check(record["verdict"] == "published", f"{what.__name__} right after the link: {record['verdict']}")

    def move(event, folder):
        if event["event"] == "compared":
            folder.rename(folder.with_name("moved"))
            folder.mkdir()
    folder = OUT / "ends-move"
    for part in ("die0", "die1", "result"):
        (folder / part).mkdir(parents=True)
    record = parent.Run(frozen("offset"), 3 * SECOND, folder / "result", [worker(die, folder / f"die{die}", entry="offset") for die in (0, 1)], tap=lambda e: move(e, folder / "result")).go()
    check(record["verdict"] == "published" and record["moved"] and os.listdir(folder / "moved") == ["joined.f32"] and not os.listdir(folder / "result"), f"a moved directory: {record['verdict']}, {record['moved']}")


def crash():
    """A worker dies in the middle of a call."""
    for die in (0, 1):
        for number in (1, 10, 16, 21, 22, 23, 27, 32):
            name = f"die {die} dies at {number}"
            record, logs = attempt(name, env=on(die, FAULT=f"{number} crash 0"))
            early = number <= LAST_STAGED
            refused(name, record, logs, "Exit", "status 137 without DONE", die, [0, 0] if early else after(die))
            check(logs[1 - die].clean and record["dies"][1 - die]["exit"] == (0 if logs[1 - die].launches else 3), f"{name}: the other die {record['dies'][1 - die]}")


def both():
    """Faults on both dies. The one that happened first stays the first."""
    for name, env, die, step in (
            ("die 1 first", ({"FAULT": "10 slow 60;11 refuse 801"}, {"FAULT": "10 refuse 802"}), 1, "Step.Context"),
            ("die 0 first", ({"FAULT": "10 refuse 802"}, {"FAULT": "10 slow 60;11 refuse 801"}), 0, "Step.Context"),
            ("a fault, then a release that hangs", ({"FAULT": "24 refuse 803;28 hang 0"}, {}), 0, "Step.CopyOut { 0: Role.Out }"),
            ("a refused launch and sync", ({}, {"FAULT": "22 refuse 804;23 refuse 805"}), 1, "Step.Launch")):
        record, logs = attempt(name, env=env)
        refused(name, record, logs, step, die=die)
        if "hangs" in name:
            check(record["dies"][0]["killed"] and event(record, "over")["t"] - record["first"]["t"] < SECOND, f"{name}: {record['dies'][0]}")
        if "sync" in name:
            cleanup = record["dies"][1]["cleanup"]
            check(cleanup["quarantined"] and len(cleanup["cleanup"]) == 6 and "Step.Sync" in cleanup["cleanup"][0] and logs[1].names[-1] == "cuCtxSynchronize",
                  f"{name}: {cleanup}")
    # The parent sleeps until both have failed, and then reads die 0 first.
    record, logs = attempt("both read at once", env=({"FAULT": "10 slow 60;11 refuse 801"}, {"FAULT": "10 refuse 802"}),
                           tap=lambda e, _: e["event"] == "prepare" and time.sleep(0.3))
    refused("both read at once", record, logs, "Step.Context", "802", 1, [0, 0])
    asleep = event(record, "prepare")["t"] + 0.3 * SECOND
    check(all(fault["t"] < asleep for fault in (record["first"], *record["later"])), "both read at once: one failed after the parent woke")
    check([fault["die"] for fault in record["later"]] == [0], f"both read at once: later {record['later']}")
    # Die 0 fails at once and says so 250 ms later. By then the parent has heard of die 1.
    record, logs = attempt("told late", env=({}, {"FAULT": "10 slow 150;11 refuse 801"}), commands={0: liar("tells late")})
    refused("told late", record, logs, "Step.Context", "802", 0, [0, 0])
    check(event(record, "halt")["die"] == 1 and [fault["die"] for fault in record["later"]] == [1], f"told late: heard first {event(record, 'halt')}, later {record['later']}")
    record, logs = attempt("told after the deadline", limit=0.5, commands={0: liar("tells after the deadline")})
    refused("told after the deadline", record, logs, "Step.Context", "802", 0, [0, 0])
    check(event(record, "halt")["verdict"] == "late", f"told after the deadline: {event(record, 'halt')}")


def dies():
    """What each worker can see and reach, read from outside while both sit in cuCtxSynchronize."""
    found = {}

    def look(event, _):
        if event["event"] != "go":
            return
        time.sleep(0.15)
        for pid in others():
            try:
                if os.readlink(f"/proc/{pid}/exe") != "/program":
                    continue
                maps = {line.split(maxsplit=5)[5].strip() for line in open(f"/proc/{pid}/maps") if len(line.split(maxsplit=5)) == 6}
                found[pid] = {"files": sorted(name for name in maps if name.startswith("/")),
                              "links": [line.split(":")[0].strip() for line in open(f"/proc/{pid}/net/dev") if ":" in line],
                              "root": sorted(os.listdir(f"/proc/{pid}/root")),
                              "spaces": {kind: os.readlink(f"/proc/{pid}/ns/{kind}") for kind in ("pid", "net", "mnt", "user", "ipc")},
                              "open": [os.readlink(f"/proc/{pid}/fd/{fd}").split(":")[0] for fd in sorted(os.listdir(f"/proc/{pid}/fd"), key=int)],
                              "limits": [line.split()[3] for line in open(f"/proc/{pid}/limits") if line.startswith("Max data size")]}
            except (OSError, IndexError) as error:
                found[pid] = {"error": repr(error)}

    record, _ = attempt("a look inside", limit=1.5, env=[{"FAULT": "23 slow 400"}] * 2, tap=look)
    check(record["verdict"] == "published" and len(found) == 2, f"found {found}")
    for pid, seen in found.items():
        check(seen.get("files") == ["/lib64/ld-linux-x86-64.so.2", "/libs/libc.so.6", "/libs/libcuda.so.1", "/program"], f"{pid} maps {seen}")
        check(seen.get("links") == ["lo"] and seen.get("root") == ["image", "lib64", "libs", "proc", "program", "trace"], f"{pid} sees {seen}")
        check(seen.get("limits") == ["536870912"], f"{pid} may use {seen}")
        check(seen.get("open") == ["pipe", "pipe", "pipe", "/trace/calls"], f"{pid} has open {seen}")
    if len(found) == 2 and all("spaces" in seen for seen in found.values()):
        one, two = (seen["spaces"] for seen in found.values())
        mine = {kind: os.readlink(f"/proc/self/ns/{kind}") for kind in one}
        check(all(len({one[kind], two[kind], mine[kind]}) == 3 for kind in one), f"shared namespaces {one} {two} {mine}")
    print("  each worker:", json.dumps(next(iter(found.values()), None)))


def liar(mode):
    return ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--proc", "/proc", "--ro-bind", "/usr", "/usr",
            "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64", "--ro-bind", str(LAB), "/lab", "/usr/bin/python3", "-IBS", "/lab/impostor.py", mode]


def unboxed(mode):
    return ["/usr/bin/python3", "-IBS", "/lab/impostor.py", mode]


def forger(change):
    """Blood's planner, with one change to its last line. `line` is that line as text."""
    code = ("import subprocess, sys\nverb = sys.argv[-1]\nout = subprocess.run(sys.argv[1:], stdout=subprocess.PIPE).stdout.decode()\n"
            f"*rest, line = out.splitlines()\n{change}\nprint(*rest, line, sep='\\n')")
    return ["/usr/bin/python3", "-IBS", "-c", code, *box(BUILD / "plan")]


def protocol():
    """A worker that lies. The honest one shows that nothing but the lie is refused."""
    for mode, verdict, step, cause in (
            ("honest", "published", None, None), ("helper", "published", None, None), ("longest line", "published", None, None),
            ("too long a line", "refused", "Protocol", "malformed line"),
            ("silent", "refused", "Exit", "status 0 without DONE"), ("leaves", "refused", "Exit", "status 0 without DONE"),
            ("garbage", "refused", "Protocol", "malformed line"), ("flood", "refused", "Protocol", "malformed line"),
            ("extra key", "refused", "Protocol", "malformed READY"), ("missing key", "refused", "Protocol", "malformed READY"),
            ("wrong type", "refused", "Protocol", "malformed READY"), ("not simulated", "refused", "Protocol", "not the fake library"),
            ("old ready", "refused", "Protocol", "READY of another run"), ("ready twice", "refused", "Protocol", "READY twice"),
            ("fault first", "refused", "Protocol", "FAULT before TROUBLE"), ("no word but fault", "refused", "Protocol", "FAULT before TROUBLE"),
            ("ready after trouble", "refused", "Step.Launch", "made up"), ("cleanup of numbers", "refused", "Step.Launch", "made up"),
            ("nothing checked", "refused", "Protocol", "not everything was read back"), ("one byte less", "refused", "Protocol", "not everything was read back"),
            ("no address", "refused", "Protocol", "READY without a PCI address"), ("other spelling", "refused", "Protocol", "READY without a PCI address"),
            ("bus 256", "refused", "Protocol", "READY without a PCI address"), ("too early", "refused", "Protocol", "READY with an impossible time"),
            ("too late", "refused", "Protocol", "READY with an impossible time"), ("back in time", "refused", "Protocol", "DONE with an impossible time"),
            ("key twice", "refused", "Protocol", "malformed line"), ("old memory", "refused", "Barrier", "other bytes are staged"),
            ("other digest", "refused", "Barrier", "other bytes are staged"), ("early", "refused", "Protocol", "DONE before GO"),
            ("old done", "refused", "Protocol", "DONE of another run"), ("other die", "refused", "Protocol", "DONE of another die"),
            ("other lanes", "refused", "Protocol", "DONE for other lanes"), ("done twice", "refused", "Protocol", "DONE after DONE"),
            ("no end", "refused", "Protocol", "malformed line"), ("bad status", "refused", "Exit", "status 3 after DONE"),
            ("lingers", "late", "Run", "deadline"), ("short", "refused", "Join", "a result of another length"),
            ("not hex", "refused", "Join", "a result that is not hex"), ("wrong", "refused", "Oracle", "1 wrong bits, first in lane")):
        for die in (0, 1):
            name = f"{mode} on die {die}"
            record, logs = attempt(name, limit=0.6 if verdict == "late" else 3, commands={die: liar(mode)})
            first = record["first"] or {"step": None, "cause": None, "die": None}
            if mode == "no end" and first["step"] == "Exit":  # its box can end before its pipe closes. Both causes are true
                step, cause = "Exit", "status 0 without DONE"
            blamed = first["die"] == (None if step in ("Join", "Oracle", "Run", None) else die)
            check(record["verdict"] == verdict and first["step"] == step and (cause is None or cause in first["cause"]) and blamed, f"{name}: {record['verdict']} {first}")
            if mode in ("fault first", "no word but fault"):
                check(record["dies"][die]["cleanup"] == {"cleanup": ["made up"], "quarantined": True}, f"{name}: forgot {record['dies'][die]['cleanup']}")
            if mode == "ready after trouble":  # refused in any case, but the record has to tell
                check("READY after TROUBLE" in [fault["cause"] for fault in record["later"]], f"{name}: believed, later {record['later']}")
            if step == "Barrier" or mode in ("old ready", "early", "not simulated", "garbage", "flood", "silent", "fault first", "no word but fault", "ready after trouble",
                                             "nothing checked", "one byte less", "no address", "other spelling", "bus 256", "too early", "too late", "key twice"):
                check(not logs[1 - die].launches, f"{name}: the honest die launched")
    record, _ = attempt("an honest planner in between", planner=forger("pass"))
    check(record["verdict"] == "published", f"an honest planner in between: {record['first']}")
    for name, change, step, cause in (
            ("a key twice in a half", "if verb == 'split': line = line[:-1] + ', \"die\": 1}'", "Split", "a malformed plan"),
            ("a key twice in the result", "if verb == 'join': line = line[:-1] + ', \"out\"' + line.split('\"out\"')[1]", "Join", "a malformed plan"),
            ("a result that is not hex", "if verb == 'join': line = line[:-3] + 'z' + line[-2:]", "Join", "the planner's result is not hex")):
        record, logs = attempt(name, planner=forger(change))
        refused(name, record, logs, step, cause)


def stale():
    """The die's memory holds the right answer of an earlier request, in the right guards. The oracle cannot tell."""
    q, scale, x = inputs()
    whole = expected("dequant", q, scale, x)
    for die, (start, end) in enumerate(((0, 257), (257, 513))):
        def leave(folder):
            (folder / f"die{die}/stale").write_bytes(b"\xc5" * 256 + whole[4 * start:4 * end] + b"\xc5" * 256)
        for name, fault in (("no kernel ran", "18 hollow 0;22 hollow 0"), ("nothing was written", "18 hollow 0"), ("no sync", "18 hollow 0;23 hollow 0")):
            record, logs = attempt(f"die {die}: {name}", env=on(die, STALE="/trace/stale", FAULT=fault), before=leave)
            refused(f"die {die}: {name}", record, logs, "Compare", "not as sent", die, [0, 0])
        record, _ = attempt(f"die {die}: control", env=on(die, STALE="/trace/stale"), before=leave)
        check(record["verdict"] == "published", f"die {die}: old memory alone, {record['first']}")
        record, logs = attempt(f"die {die}: written, but no kernel ran", env=on(die, STALE="/trace/stale", FAULT="22 hollow 0"), before=leave)
        refused(f"die {die}: written, but no kernel ran", record, logs, "Collect", "never written", die, after(die))


def partial():
    """Bytes that the kernel or a copy leaves out, above all where the old check could not see them."""
    good = frozen("dequant")
    # In these two lanes, and in all of these small requests, the bytes that were missing used to look right.
    for entry, lane, masks in (("dequant", 196, range(1, 16)), ("unsigned_offset", 173, range(1, 16)), ("offset", 256, (4, 15)), ("unsigned_weight", 257, (4, 15)), ("dequant", 512, (1, 8, 15))):
        for mask in masks:
            die = int(lane >= 257)
            name = f"{entry} lane {lane} without bytes {mask:04b}"
            record, logs = attempt(name, entry, env=on(die, SKIP=f"{lane - 257 * die} {mask}"))
            refused(name, record, logs, "Collect", "never written", die, after(die))
            check(all(one.clean for one in logs) and record["dies"][die]["cleanup"] == {"cleanup": [], "quarantined": False}, f"{name}: {record['dies'][die]['cleanup']}")
    for word in ("a5a5a53f", "0000007f"):
        small = {"entry": "dequant", "scale": 0x3f800000, "q": "0101", "x": 2 * word}
        for mask in range(1, 16):
            for die in (0, 1):
                record, logs = attempt(f"{word} on die {die} without {mask:04b}", request=small, env=on(die, SKIP=f"0 {mask}"))
                refused(f"{word} on die {die} without {mask:04b}", record, logs, "Collect", "never written", die, after(die))
        record, _ = attempt(f"{word} whole", request=small)
        check(record["verdict"] == "published", f"{word} whole: {record['first']}")
    right = expected("dequant", *inputs())
    zero = next(i for i in range(256) if right[4 * i:4 * i + 4] == bytes(4))
    guard, q, x = 256, bytes.fromhex(good["q"]), bytes.fromhex(good["x"])
    nil = next(i for i in range(256) if x[4 * i:4 * i + 4] == bytes(4))
    for call, start, count, step, cause in (
            (19, guard + q.index(0), 1, "Compare", "not as sent"), (20, guard + 4 * nil, 4, "Compare", "not as sent"), (21, guard, 1, "Compare", "not as sent"),
            (24, guard + 4 * zero, 4, "Collect", "came back short"), (25, guard + 4 * zero, 4, "Collect", "came back short"), (24, 0, 1, "Collect", "came back short"),
            (26, guard + q.index(0), 1, "Step.Verify", "an input or its guard changed"), (27, guard + 4 * nil, 4, "Step.Verify", "an input or its guard changed"),
            (27, 0, 1, "Step.Verify", "an input or its guard changed")):
        name = f"copy {call} leaves out {count} from {start}"
        record, logs = attempt(name, env=on(0, SHORT=f"{call} {start} {count}"))
        refused(name, record, logs, step, cause, 0, after(0) if call > LAST_STAGED else [0, 0])
        check(all(one.clean for one in logs), f"{name}: not clean")


def strays():
    """A worker without a box leaves a process behind that holds none of its pipes. It is gone before a result appears."""
    for die in (0, 1):
        left = {}

        def tap(event, _):
            if event["event"] == "compared":  # the planner's box may still be on its way out here, and is not what this is about
                left["strays"] = sum(b"leaves a process" in command_line(pid) for pid in others())
            elif event["event"] == "published":
                left["all"] = len(others())

        record, _ = attempt(f"behind die {die}", commands={die: ["/usr/bin/python3", "-IBS", "/lab/impostor.py", "leaves a process"]}, tap=tap)
        check(record["verdict"] == "published" and left == {"strays": 1, "all": 0},
              f"behind die {die}: {record['verdict']} {record['first']}, processes at the comparison and the result {left}")


def oracle():
    """Every single wrong bit, in the comparison itself, and a few through the whole run."""
    for entry in ENTRIES:
        right = expected(entry, *inputs())
        check(reference(frozen(entry)) == right and parent.hashlib.sha256(right).hexdigest() == DIGESTS[entry], f"{entry}: another reference")
        missed, value = 0, int.from_bytes(right, "little")
        for bit in range(8 * len(right)):
            verdict = compare(right, (value ^ 1 << bit).to_bytes(len(right), "little"))
            missed += (verdict["wrong_bits"], verdict["first_wrong_lane"]) != (1, bit // 32)
        check(not missed and compare(right, right)["wrong_bits"] == 0, f"{entry}: {missed} of {8 * len(right)} wrong bits not noticed")
        halves = right[4 * 257:] + right[:4 * 257]
        check(all(compare(right, other)["wrong_bits"] for other in (halves, right[:-4], right + bytes(4), b"")), f"{entry}: swapped, short or long")
    right = expected("dequant", *inputs())
    zero = next(i for i in range(513) if right[4 * i:4 * i + 4] == bytes(4))  # +0 and -0 are equal as numbers
    for lane, bit in ((0, 0), (256, 31), (257, 0), (512, 31), (300, 12), (zero, 31)):
        die = int(lane >= 257)
        name = f"lane {lane} bit {bit}"
        record, logs = attempt(name, env=on(die, FLIP=f"{lane - 257 * die} {bit}"))
        refused(name, record, logs, "Oracle", f"1 wrong bits, first in lane {lane}", None, [1, 1])


def images():
    """An image that is not the pinned one is never handed to the driver."""
    good = (BUILD / "images/dequant.cubin").read_bytes()
    folder = OUT / "images"
    folder.mkdir()
    for number, (name, data) in enumerate((("one bit", good[:1300] + bytes([good[1300] ^ 1]) + good[1301:]), ("cut short", good[:-1]), ("empty", b""),
                                           ("one byte more", good + b"\0"), ("another kernel", (BUILD / "images/offset.cubin").read_bytes()))):
        path = folder / str(number)
        path.write_bytes(data)
        for die in (0, 1):
            record, logs = attempt(f"{name} on die {die}", image={die: path})
            refused(f"{name} on die {die}", record, logs, "Step.Check", "manifest", die, [0, 0])
            check(not logs[die].calls, f"{name}: {len(logs[die].calls)} calls")
    path = folder / "same"
    path.write_bytes(good)
    record, _ = attempt("a copy of the right one", image={0: path, 1: path})
    check(record["verdict"] == "published", f"a copy: {record['first']}")


def lock():
    """A libcuda.so.1 that is not the fake cannot be loaded, whatever else it exports."""
    for die in (0, 1):
        record, logs = attempt(f"on die {die}", fake={die: BUILD / "unlocked/libcuda.so.1"})
        refused(f"on die {die}", record, logs, "Exit", "status 127 without DONE", die, [0, 0])
        check(not logs[die].lines and "undefined symbol: k80_fake_driver" in record["dies"][die]["stderr"], f"{record['dies'][die]['stderr']}")


def request():
    """What cannot be split starts no worker. Other sizes work, on the same images."""
    good = frozen("dequant")
    lanes = lambda n, entry="dequant": {"entry": entry, "scale": good["scale"], "q": (good["q"] * 5)[:2 * n], "x": (good["x"] * 5)[:8 * n]}
    for name, change, cause in (
            ("no lanes", lanes(0), "too small for two dies"), ("one lane", lanes(1), "too small for two dies"), ("2049 lanes", lanes(2049), "more lanes than two blocks hold"),
            ("another kernel", good | {"entry": "swap"}, "unknown entry"), ("x too short", good | {"x": good["x"][:-8]}, "x needs 4 bytes a lane"),
            ("an infinite scale", good | {"scale": 0x7f800000}, "expected finite inputs"), ("a NaN in x", good | {"x": "0000c07f" + good["x"][8:]}, "expected finite inputs"),
            ("half a byte", good | {"q": good["q"][:-1]}, "malformed request"), ("another key", good | {"extra": 1}, "malformed request"), ("a scale of 33 bits", good | {"scale": 1 << 32}, "not FP32")):
        record, _ = attempt(name, request=change)
        refused(name, record, [], "Split", cause)
        check(not record["dies"], f"{name}: a worker was started")
    for name, change in (("1025 lanes", lanes(1025)), ("a result beyond FP32", good | {"scale": 0x7f7fffff})):
        record, _ = attempt(name, request=change)
        refused(name, record, [], "Reference", "the oracle cannot check this")
        check(not record["dies"], f"{name}: a worker was started")
    for entry, n, cut in (("dequant", 2, [1, 1]), ("offset", 3, [2, 1]), ("unsigned_weight", 514, [257, 257]), ("unsigned_offset", 1024, [512, 512])):
        record, logs = attempt(f"{n} lanes", request=lanes(n, entry))
        check(record["verdict"] == "published" and [d["lanes"] for d in record["dies"]] == cut, f"{n} lanes: {record['first']}")


def command():
    """The parent as a program of its own: exit status, SIGTERM, SIGHUP, and its sudden death."""
    def start(name, *args, **env):
        folder = OUT / f"command-{name}"
        folder.mkdir()
        return folder, subprocess.Popen(["/usr/bin/python3", "-IBS", str(LAB / "parent.py"), *args, str(folder)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env={"PATH": "/usr/bin", **{f"FAKE_CUDA_{key}": value for key, value in env.items()}})

    def staged(folder, calls):
        end = time.monotonic() + 3
        while time.monotonic() < end and not all(len(Calls(folder / f"die{die}").calls) == calls for die in (0, 1)):
            time.sleep(0.005)
        return all(len(Calls(folder / f"die{die}").calls) == calls for die in (0, 1))

    folder, process = start("good", "offset", "3")
    out, err = process.communicate()
    check(process.returncode == 0 and out.decode() == f"published offset simulated {DIGESTS['offset']}\n" and not err
          and sorted(os.listdir(folder)) == ["die0", "die1", "joined.f32", "record.json"], f"good: {process.returncode} {out} {err}")
    done = subprocess.run(["/usr/bin/python3", "-IBS", str(LAB / "parent.py"), "offset", "3", str(folder)], capture_output=True, env={})
    check(done.returncode == 64, f"a used directory: {done.returncode}")
    for args in ((), ("swap", "3"), ("offset", "0"), ("offset", "nan"), ("offset", "inf"), ("offset", "-1"), ("offset", "3", "4")):
        folder, process = start("-".join(("bad", *args)), *args)
        process.communicate()
        check(process.returncode == 64 and not os.listdir(folder), f"{args}: {process.returncode} {os.listdir(folder)}")
    folder, process = start("unread", "offset", "3")
    process.stdout.close()
    check(process.wait() == 0 and sorted(os.listdir(folder)) == ["die0", "die1", "joined.f32", "record.json"], f"nobody reads the last line: {process.returncode} {process.stderr.read()}")
    process.stderr.close()
    for number, calls, sign in ((14, "before GO", signal.SIGHUP), (23, "after GO", signal.SIGTERM)):
        folder, process = start(f"term-{number}", "offset", "20", FAULT=f"{number} hang 0")
        check(staged(folder, number), f"{calls}: not hanging")
        process.send_signal(sign)
        sent = time.monotonic()
        process.communicate()
        record = json.loads((folder / "record.json").read_text())
        check(process.returncode == 2 and record["verdict"] == "stopped" and not (folder / "joined.f32").exists() and [d["killed"] for d in record["dies"]] == [True, True]
              and time.monotonic() - sent < 1.5 and alone(), f"{sign.name} {calls}: {process.returncode} {record['first']}")
        folder, process = start(f"kill-{number}", "offset", "20", FAULT=f"{number} hang 0")
        check(staged(folder, number) and len(others()) >= 5, f"{calls}: not hanging")
        process.kill()
        killed = time.monotonic()
        gone = alone()
        check(gone and not (folder / "joined.f32").exists() and not (folder / "record.json").exists(), f"SIGKILL {calls}: left {others()}")
        print(f"  the parent killed {calls}: everything gone within {1000 * (time.monotonic() - killed):.0f} ms")
        process.communicate()


def elsewhere(body, *args):
    """Run it in a process of its own, which may have children and threads and may be interrupted. Returns what it returns."""
    read, write = os.pipe()
    sys.stdout.flush()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        try:
            os.write(write, json.dumps(body(*args)).encode())
        finally:
            os._exit(0)
    os.close(write)
    with open(read, "rb") as said:
        answer = said.read()
    os.waitpid(pid, 0)
    return json.loads(answer) if answer else None


def apart():
    """A caller with a life of its own. None of its processes, descriptors or settings is touched, however it ends."""
    def ask(name, limit=3.0, stop=None, **env):
        folder = OUT / f"apart-{name}"
        for part in ("die0", "die1", "result"):
            (folder / part).mkdir(parents=True)
        commands = [worker(die, folder / f"die{die}", entry="offset", env=[(f"FAKE_CUDA_{k}", v) for k, v in env.items()]) for die in (0, 1)]
        return folder, lambda: parent.apart(frozen("offset"), round(limit * SECOND), folder / "result", commands, stop)

    def outcome(folder):
        there = sorted(os.listdir(folder / "result"))
        return there, json.loads((folder / "result/record.json").read_text()) if "record.json" in there else None

    def busy(ignore):
        """Next to a child, whose own child is orphaned meanwhile, and to a thread."""
        if ignore:
            signal.signal(signal.SIGCHLD, signal.SIG_IGN)
        note = OUT / f"theirs-{ignore}"
        theirs = subprocess.Popen(["/usr/bin/python3", "-IBS", "-c", "import os, sys, time\npid = os.fork()\nif pid == 0:\n  os.setsid()\n  time.sleep(30)\n"
                                   "open(sys.argv[1], 'w').write(f'{pid}.')\ntime.sleep(0.05)\nos._exit(7)", str(note)])
        while not note.exists() or not note.read_text().endswith("."):
            time.sleep(0.002)
        orphan, thread = int(note.read_text()[:-1]), threading.Thread(target=time.sleep, args=(0.5,))
        thread.start()
        refusals = []
        folder, _ = ask(f"refused-{ignore}")
        try:
            parent.Run(frozen("offset"), SECOND, folder / "result", [["/bin/false"]] * 2).go()
        except RuntimeError as error:
            refusals.append(str(error))
        before = {fd: os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{fd}")}
        folder, call = ask(f"busy-{ignore}", FAULT="23 slow 100")
        record = call()
        after = {fd: os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd") if os.path.exists(f"/proc/self/fd/{fd}")}
        lives = os.path.exists(f"/proc/{orphan}") and open(f"/proc/{orphan}/stat").read().rsplit(")", 1)[1].split()[0] != "Z"
        status = theirs.wait()
        os.kill(orphan, signal.SIGKILL)
        thread.join()
        return [record["verdict"], record == outcome(folder)[1], lives, status, parent.subreaper(), before == after, len(refusals)]

    for ignore in (False, True):  # with SIGCHLD ignored nobody can learn a status, and Python says 0
        seen = elsewhere(busy, ignore)
        check(seen == ["published", True, True, 0 if ignore else 7, 0, True, 1], f"a busy caller{' that ignores SIGCHLD' if ignore else ''}: {seen}")
        check(alone(), f"a busy caller: {others()} left")

    def not_alone(what):
        """One reason at a time why `Run` has to refuse."""
        folder, _ = ask(f"next-to-{what.replace(' ', '-')}")
        if what == "a child":
            subprocess.Popen(["/usr/bin/python3", "-IBS", "-c", "import time; time.sleep(60)"])
        elif what == "a thread":
            threading.Thread(target=time.sleep, args=(60,), daemon=True).start()
        else:
            signal.signal(signal.SIGCHLD, signal.SIG_IGN if what == "SIGCHLD ignored" else lambda *_: None)
        try:
            return parent.Run(frozen("offset"), SECOND, folder / "result", [["/bin/false"]] * 2).go()["verdict"]
        except RuntimeError as error:
            return str(error)

    for what, why in (("a child", "another thread or a child"), ("a thread", "another thread or a child"), ("SIGCHLD ignored", "somebody else hears"), ("SIGCHLD handled", "somebody else hears")):
        seen = elsewhere(not_alone, what)
        check(seen and why in seen, f"a request next to nothing but {what}: {seen}")
        fresh()

    def closed(numbers, name, stops):
        """A caller without its standard files. What it opens next gets their numbers."""
        for fd in numbers:
            os.close(fd)
        stop, _ = os.pipe2(os.O_CLOEXEC) if stops else (None, None)
        folder, call = ask(name, stop=stop)
        return [stop, call()["verdict"], outcome(folder)[0]]

    for numbers in ((0,), (1,), (0, 1), (0, 1, 2)):
        for stops in (False, True):
            name = f"closed-{'-'.join(map(str, numbers))}-{'stop' if stops else 'folder'}"
            seen = elsewhere(closed, numbers, name, stops)
            check(seen == [numbers[0] if stops else None, "published", ["joined.f32", "record.json"]], f"a caller with {numbers} closed, {'a stop' if stops else 'the folder'} in its place: {seen}")
            check(alone(), f"{name}: {others()} left")

    def interrupted(seconds, call, strike=None):
        """By a timer, or as soon as `strike` returns, which runs in a thread. Says how it ended and how many children are left."""
        def ring(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGALRM, ring)
        if strike:
            threading.Thread(target=lambda: strike() and signal.pthread_kill(threading.main_thread().ident, signal.SIGALRM), daemon=True).start()
        else:
            signal.setitimer(signal.ITIMER_REAL, seconds)
        try:
            return [call()["verdict"], 0]
        except (KeyboardInterrupt, RuntimeError) as error:
            return ["interrupted" if type(error) is KeyboardInterrupt else str(error), len(parent.children())]

    def wait_for(what):
        end = time.monotonic() + 5
        while not what() and time.monotonic() < end:
            time.sleep(0.005)
        return True

    # Both workers hang, so the end takes 0.3 s, and only a caller that waits for it has no child left.
    folder, call = ask("waits", limit=20, FAULT="14 hang 0")
    seen = elsewhere(interrupted, 0, call, lambda: wait_for(lambda: all(len(Calls(folder / f"die{die}").calls) == 14 for die in (0, 1))))
    gone = alone()
    there, record = outcome(folder)
    check(gone and seen == ["interrupted", 0] and there == ["record.json"] and record["verdict"] == "stopped", f"interrupted while both hang: {seen}, {there}, {others()} left")

    # The request's own process ends without a chance to clean up. Its workers have no box and a session of their own.
    for how, number, wanted in (("killed", -1, "without a record"), ("killed from outside", 0, "without a record"), ("stopped, and the caller interrupted", -1, "interrupted")):
        folder = OUT / f"apart-{how.replace(' ', '-')}"
        folder.mkdir()
        commands = [["/usr/bin/python3", "-IBS", "-c", "import os, sys, time; os.setsid(); open(sys.argv[1], 'w').close(); time.sleep(60)", str(folder / f"up{die}")] for die in (0, 1)]
        (folder / "result").mkdir()

        def strike():
            wait_for(lambda: all((folder / f"up{die}").exists() for die in (0, 1)))
            # The first is what `apart` started, and the last is `serve`. They can be the same.
            servers = sorted(int(name) for name in os.listdir("/proc") if name.isdigit() and command_line(name).endswith(b"parent.py\0-\0"))
            os.kill(servers[number], signal.SIGSTOP if "stopped" in how else signal.SIGKILL)
            return "stopped" in how
        seen = elsewhere(interrupted, 0, lambda: parent.apart(frozen("offset"), 20 * SECOND, folder / "result", commands), strike)
        check(seen and wanted in seen[0] and all((folder / f"up{die}").exists() for die in (0, 1)) and not os.listdir(folder / "result"), f"the request's process {how}: {seen}, {os.listdir(folder)}")
        check(alone(), f"the request's process {how}: {[command_line(pid)[-40:] for pid in others()]} left")
        fresh()

    ends = OrderedDict()
    for number in range(16):
        folder, call = ask(f"cut-{number}", FAULT="23 slow 30")
        seen = elsewhere(interrupted, 0.01 + 0.015 * number, call)
        gone = alone()
        there, record = outcome(folder)
        verdict = record and record["verdict"]
        ends[verdict] = ends.get(verdict, 0) + 1
        check(gone and seen and seen[1] == 0 and there == {None: [], "published": ["joined.f32", "record.json"]}.get(verdict, ["record.json"]) and verdict in (None, "published", "stopped"),
              f"interrupted {number}: {seen}, {there}, {verdict}, {others()} left")
    print("  a caller interrupted at 16 moments:", dict(ends))
    for number, step in ((14, "Prepare"), (23, "Run")):
        folder, call = ask(f"killed-{number}", limit=20, FAULT=f"{number} hang 0")
        pid = os.fork()
        if pid == 0:
            call()
            os._exit(0)
        end = time.monotonic() + 3
        while time.monotonic() < end and not all(len(Calls(folder / f"die{die}").calls) == number for die in (0, 1)):
            time.sleep(0.005)
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        gone, (there, record) = alone(2), outcome(folder)
        check(gone and there == ["record.json"] and record["verdict"] == "stopped" and (record["first"]["step"], record["first"]["cause"]) == (step, "the caller is gone"),
              f"the caller killed during call {number}: {others()} left, {there}, {record and record['first']}")
    stop, told = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    os.write(told, b"mine")
    folder, call = ask("told", stop=stop)
    record = call()
    check(record["verdict"] == "stopped" and record["first"]["cause"] == "told to stop" and os.read(stop, 9) == b"mine", f"a stop of the caller's: {record['first']}")
    os.close(stop)
    os.close(told)


GROUPS = [publish, once, twins, dies, lock, images, request, barrier, solo, veto, fatal, both, crash, stop, late, order, ready, stale, partial, copies, oracle, protocol, strays, ends,
          apart, command, hollow, faults, hang]


def main(names):
    global group, log
    known = {one.__name__: one for one in GROUPS}
    if names == ["list"]:
        for name, one in known.items():
            print(f"{name:9} {one.__doc__.splitlines()[0]}")
        return 0
    if set(names) - set(known):
        print(f"no such group: {', '.join(sorted(set(names) - set(known)))}", file=sys.stderr)
        return 64
    links = [line.split(":")[0].strip() for line in open("/proc/net/dev") if ":" in line]
    nodes = [str(path) for path in Path("/").glob("dev/*")]
    if os.getpid() != 1 or links != ["lo"] or nodes or others():
        print(f"needs an empty namespace of its own: PID {os.getpid()}, links {links}, nodes {nodes}, others {others()}", file=sys.stderr)
        return 64
    if now() - time.monotonic_ns() < 100 * SECOND:
        print("CLOCK_BOOTTIME and CLOCK_MONOTONIC have to be far apart here, or nobody would notice if one were read for the other", file=sys.stderr)
        return 64
    began = time.monotonic()
    OUT.mkdir()
    with open(RECORDS, "w") as log:
        for name in names or known:
            group, start = name, time.monotonic()
            known[name]()
            passed, total = tally[name]
            print(f"{passed:5}/{total:<5} {name:9} {time.monotonic() - start:5.1f} s  {known[name].__doc__.splitlines()[0]}", flush=True)
    failed = sum(total - passed for passed, total in tally.values())
    print(f"{'FAIL' if failed else 'PASS'} {sum(p for p, _ in tally.values())} checks passed, {failed} failed, {attempts} pairs of workers, "
          f"{time.monotonic() - began:.0f} s, simulated dies only")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
