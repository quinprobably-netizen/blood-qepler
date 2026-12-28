#!/usr/bin/env python3
"""Rehearse how a supervised worker ends, with dummy processes, and record what the kernel shows.

run.sh starts this as PID 1 of an empty offline sandbox. Every other process there is its own, and
any process that loses its parent comes back to it to be reaped. Anywhere else it refuses to start.

In each case a guard starts a dummy worker. When one of them says an awaited word, this sends a
signal and watches until the sandbox is empty. It writes one JSON object per line to stdout. The
last one is the verdict, which judge() computes from the lines before it.

Where a guard gets telemetry, synthetic.py makes it up. No sensor, launcher, driver or card is
involved, and no verdict here is an approval.
"""
import ctypes
import hashlib
import json
import math
import os
import select
import signal
import socket
import struct
import sys
import time
import uuid
from pathlib import Path
from signal import SIGCONT, SIGKILL, SIGSTOP, SIGTERM, SIGUSR1
from typing import NamedTuple

HERE = Path(__file__).resolve().parent
LIMIT, GRACE = 1, 0.2  # seconds that the guard gives the worker where stopping is rehearsed
BOUND = 0.5  # seconds a worker may outlive its guard: the longest gap between two rows of telemetry
STOP = 1  # second from a trip until the worker is gone. A lease and GRACE fit in as well
PATIENCE = 10  # seconds for anything that is not itself measured, on a busy machine
TICK = 0.02  # seconds. A longer pause between two looks is a stall of this process. It never makes the allowed time longer
ATTEMPTS = 3  # at a case that only a stall of this process made late
DEVICES = {"console", "core", "fd", "full", "null", "ptmx", "pts", "random", "shm", "stderr", "stdin", "stdout",
           "tty", "urandom", "zero"}
FINE, HOT = "[NOW,40,45,41,43]", "[NOW,97,45,41,43]"  # rows of synthetic.py: harmless, and die 0 at its power limit
LATE = (("keeper", "lease"), ("guard", "gap"))  # without a new row both run out of time at the same moment, and both say so
ENDS = {"work": (0, False, False), "leave": (0, False, True), "alone": (-9, False, False), "stubborn": (None, True, True)}  # `stopped` of each dummy


class Case(NamedTuple):
    guard: str  # guard.py, or one of the wrong guards in careless()
    worker: str
    actions: tuple  # (awaited word, signal to send or None, role that receives it)
    exit: int  # of the guard, negative for a signal
    allowed: float = BOUND  # seconds from the first action until no process is left
    expected: tuple = ()  # problems that judge() has to find with a wrong guard
    limit: float = PATIENCE  # seconds the guard gives the worker
    grace: float = GRACE  # seconds the worker has after SIGTERM
    delay: float = 0  # seconds between the first awaited word and its signal
    steps: tuple = ()  # of synthetic.py, whose rows the guard gets
    stops: tuple = ()  # (who, why) of every `stopping` that guard.py and its keeper have to write. No other is accepted


CASES = {
    "normal exit": Case("guard.py", "work", (("done", None, None),), 0),
    "helper left behind": Case("guard.py", "leave", (("done", None, None),), 1),
    "worker killed": Case("guard.py", "alone", (("ready", SIGKILL, "worker"),), 1),
    "guard killed": Case("guard.py", "stubborn", (("ready", SIGKILL, "guard"),), -9, grace=PATIENCE),  # nobody waits for a grace period
    "guard killed while stopping": Case("guard.py", "stubborn", (("stopping", SIGKILL, "guard"),), -9, limit=LIMIT, stops=(("keeper", "limit"),)),
    "guard told to stop": Case("guard.py", "stubborn", (("ready", SIGTERM, "guard"),), 2, GRACE + BOUND, stops=(("guard", "signal"),)),
    "time limit": Case("guard.py", "stubborn", (("stopping", None, None),), 2, GRACE + BOUND, limit=LIMIT, stops=(("keeper", "limit"),)),
    "guard frozen": Case("guard.py", "stubborn", (("ready", SIGSTOP, "guard"), ("stopped", SIGCONT, "guard")), 2,
                         STOP, stops=(("keeper", "lease"),)),
    # The guard gives the keeper a second more than LIMIT, then GRACE and 0.25 s, and kills it.
    "keeper frozen": Case("guard.py", "stubborn", (("ready", SIGSTOP, "keeper"),), 2, LIMIT + 1 + GRACE + 0.25 + BOUND, limit=LIMIT,
                          stops=(("guard", "limit"),)),
    "telemetry: normal exit": Case("guard.py", "work", (("done", None, None),), 0, STOP, steps=(FINE,)),
    "telemetry: trip": Case("guard.py", "stubborn", (("ready", SIGUSR1, "source"),), 2, STOP, steps=(FINE, HOT), stops=(("guard", "reading"),)),
    "telemetry: silent": Case("guard.py", "stubborn", (("ready", SIGUSR1, "source"),), 2, STOP, steps=(FINE, "silent"), stops=LATE),
    "telemetry: source killed": Case("guard.py", "stubborn", (("ready", SIGKILL, "source"),), 2, STOP, steps=(FINE,), stops=(("guard", "ended"),)),
    "telemetry: guard killed": Case("guard.py", "stubborn", (("ready", SIGKILL, "guard"),), -9, steps=(FINE,)),
    "telemetry: guard frozen": Case("guard.py", "stubborn", (("ready", SIGSTOP, "guard"), ("stopped", SIGCONT, "guard")), 2, STOP, steps=(FINE,),
                                    stops=LATE),
    "control: deaf to telemetry": Case("plain", "stubborn", (("ready", SIGUSR1, "source"),), -9, STOP, ("survived",), steps=(FINE, HOT)),
    "control: orphan": Case("plain", "stubborn", (("ready", SIGKILL, "guard"),), -9, expected=("survived",)),
    "control: orphaned helper": Case("death signal", "stubborn", (("ready", SIGKILL, "guard"),), -9, expected=("survived",)),
    "control: reload": Case("reload", "alone", (("ready", SIGKILL, "worker"),), 1, PATIENCE, ("started again",)),
}
# The guard dies at 24 moments of the launch: within the first 0.4 ms, then up to 50 ms after it is armed.
CASES |= {f"guard killed at launch {i:02}": Case("guard.py", "stubborn", (("armed", SIGKILL, "guard"),), -9, delay=delay)
          for i, delay in enumerate([i * 25e-6 for i in range(16)] + [i * i * 0.8e-3 for i in range(1, 9)])}


# Dummies


def word(name):
    os.write(2, json.dumps({"event": name}).encode())


def dummy(kind):
    """The worker. `leave` and `stubborn` start a helper, as a launcher might. `stubborn` ignores SIGTERM."""
    if kind == "stubborn":
        signal.signal(SIGTERM, signal.SIG_IGN)
    helper = kind in ("leave", "stubborn") and os.fork() == 0
    signal.alarm(30)  # ends a dummy even if everything else here fails
    if not helper:
        word("ready")
        if kind in ("work", "leave"):
            time.sleep(0.05)
            word("done")
            return
    while True:
        signal.pause()


def careless(kind, worker):
    """Guards with one fault each. A drill that accepts them proves nothing."""
    def start(worker):
        pid = os.fork()
        if pid == 0:
            if kind == "death signal":
                ctypes.CDLL(None).prctl(1, SIGKILL)  # PR_SET_PDEATHSIG covers the worker, never its helper
            os.execv(sys.executable, command("worker", worker))
        return os.waitpid(pid, 0)[1]

    if start(worker) and kind == "reload":
        start("work")
    sys.exit(1)


def command(*args):
    return [sys.executable, "-IBS", str(HERE / "drill.py"), *args]


# Observer


def now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def processes():
    """Every process in this PID namespace except this one."""
    found = []
    for pid in sorted(int(name) for name in os.listdir("/proc") if name.isdigit()):
        try:
            state, parent = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[:2]
            args = Path(f"/proc/{pid}/cmdline").read_text().split("\0")[:-1]
        except (FileNotFoundError, ProcessLookupError):
            continue
        if pid != os.getpid():
            found.append({"pid": pid, "parent": int(parent), "state": state, "command": args})
    return found


def send(pid, number):
    """Signal one process of this namespace, unless it has already ended."""
    try:
        os.kill(pid, number)
    except ProcessLookupError:
        pass


def last_pid():
    """The newest PID given out in this namespace, so even a process too brief to be seen is counted."""
    return int(Path("/proc/loadavg").read_text().split()[-1])


def isolation(outside):
    """What this process can reach, and the reasons not to start anything here."""
    facts = {
        "pid": os.getpid(), "others": len(processes()), "files": sorted(map(int, os.listdir("/proc/self/fd")))[:-1],
        "namespaces": [os.readlink(f"/proc/self/ns/{name}") for name in ("ipc", "mnt", "net", "pid", "user")],
        "outside": outside, "interfaces": [name for _, name in socket.if_nameindex()],
        "devices": sorted(os.listdir("/dev")), "root": sorted(os.listdir("/")),
    }
    checks = {
        "not PID 1": facts["pid"] == 1, "other processes": facts["others"] == 0, "inherited files": facts["files"] == [0, 1, 2],
        "shared namespace": len(outside) == 5 and not set(outside) & set(facts["namespaces"]),
        "network": facts["interfaces"] == ["lo"], "devices": set(facts["devices"]) <= DEVICES,
        "host files": facts["root"] == ["dev", "drill", "lib", "lib64", "proc", "usr"],
    }
    return facts, [name for name, good in checks.items() if not good]


def observe(name, case, emit, attempt=1):
    """Run one case and return its events. The sandbox is empty again afterwards, or this raises."""
    events = []

    def note(event, **facts):
        events.append(emit(event, case=name, attempt=attempt, **facts))
        return events[-1]["t"]

    # One for the words of the worker, one for the events of the guard
    (words, their_words), (told, their_events) = pairs = [socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET) for _ in range(2)]
    for ours, _ in pairs:
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    files, args, roles = [(their_words.fileno(), 1), (their_words.fileno(), 2), (their_events.fileno(), 10)], ["--events-fd", "10"], {}
    if case.steps:
        rows, write = os.pipe()
        stream = [sys.executable, "-IBS", str(HERE / "synthetic.py"), *case.steps]
        roles["source"] = os.posix_spawn(stream[0], stream, {}, file_actions=[(os.POSIX_SPAWN_DUP2, write, 1)])
        os.close(write)
        note("spawned", role="source", pid=roles["source"], command=stream)
        select.select([rows], [], [], PATIENCE)  # the guard gives up on a stream that starts too late
        files, args = [*files, (rows, 11)], [*args, "--telemetry-fd", "11"]
    if case.guard == "guard.py":
        args = [sys.executable, "-IBS", str(HERE / "guard.py"), *args, str(case.limit), str(case.grace), *command("worker", case.worker)]
    else:
        args = command("careless", case.guard, case.worker)
    roles["guard"] = os.posix_spawn(args[0], args, {}, file_actions=[(os.POSIX_SPAWN_DUP2, *file) for file in files])
    note("spawned", role="guard", pid=roles["guard"], command=args)
    if case.steps:
        os.close(rows)
    for _, theirs in pairs:
        theirs.close()
    actions, left, stalled, looked, talking = list(case.actions), PATIENCE, 0, now() / 1e9, [words, told]

    def listen(ours):
        """Take every waiting message. The kernel, not the sender, says which PID it came from."""
        nonlocal left, stalled, looked
        while True:
            try:
                data, extra, *_ = ours.recvmsg(4096, socket.CMSG_SPACE(12), socket.MSG_DONTWAIT)
            except BlockingIOError:
                return
            if not data:
                talking.remove(ours)  # every process that could write is gone
                return
            pid = struct.unpack("3i", extra[0][2])[0]
            try:
                said = json.loads(data)
                heard = said.pop("event")
            except (ValueError, KeyError, AttributeError, TypeError):
                heard, said = None, {"text": data.decode(errors="replace")}
            note("said", word=heard, pid=pid, on="events" if ours is told else "words", facts=said)
            for role, first in (("worker", "ready"), ("keeper", "launched")):
                if heard == first:
                    roles.setdefault(role, pid)
            if actions and heard == actions[0][0]:
                _, number, role = actions.pop(0)
                time.sleep(case.delay)
                target = roles.get(role)
                began = note("action", word=heard, signal=number, role=role, pid=target, roles=dict(roles),
                             last_pid=last_pid(), processes=processes())
                if number and target:
                    send(target, number)
                if len(actions) == len(case.actions) - 1:
                    left, stalled, looked = case.allowed, 0, began / 1e9

    def reap():
        """Reap what has ended. True once this process has no child, so the namespace is empty."""
        try:
            while (done := os.waitpid(-1, os.WNOHANG))[0]:
                note("reaped", pid=done[0], status=os.waitstatus_to_exitcode(done[1]))
                if done[0] == roles["guard"] and "source" in roles:  # nobody needs it now, and it is a child of this process
                    send(roles["source"], SIGKILL)
        except ChildProcessError:
            return True
        return False

    def look():
        """Listen and reap until the namespace is empty (True), or until the time is used up."""
        nonlocal left, stalled, looked
        while True:
            for ours in list(talking):
                listen(ours)
            done = reap()
            at = now() / 1e9
            left -= min(at - looked, TICK)
            stalled += max(at - looked - TICK, 0)
            looked = at
            if done or left < 0:
                return done
            select.select(talking, [], [], 0.001)

    if not look():
        survivors = processes()
        note("survivors", processes=survivors)
        for process in survivors:
            send(process["pid"], SIGKILL)
        left = PATIENCE
        if not look():
            raise SystemExit(f"{name}: could not empty the sandbox")
    for ours in list(talking):
        listen(ours)
    for ours, _ in pairs:
        ours.close()
    note("empty", last_pid=last_pid(), stalled=round(stalled * 1e9), processes=processes())
    return events


RECORD = {  # the lines of one case, each with these fields beside n, t, event, case and attempt
    "spawned": {"role": str, "pid": int, "command": list},
    "said": {"word": str | None, "pid": int, "on": str, "facts": dict},
    "action": {"word": str, "signal": int | None, "role": str | None, "pid": int | None, "roles": dict, "last_pid": int, "processes": list},
    "reaped": {"pid": int, "status": int},
    "survivors": {"processes": list},
    "empty": {"last_pid": int, "stalled": int, "processes": list},
}


def whole(line):
    """Whether a line of the record has all of its fields. None of them is a bool, which Python would take for an int."""
    fields = RECORD.get(line.get("event"))
    return fields is not None and all(name in line and isinstance(line[name], kind) and type(line[name]) is not bool
                                      for name, kind in {"t": int, **fields}.items())


def judge(case, events):
    """The problems in one recorded case, from its events alone. Missing evidence is a problem."""
    if not all(map(whole, events)):
        return ["damaged record"]
    kinds = {kind: [e for e in events if e["event"] == kind] for kind in RECORD}
    actions, empty = kinds["action"], kinds["empty"]
    if ([s["role"] for s in kinds["spawned"]] != ["source"] * bool(case.steps) + ["guard"]
            or [(a["word"], a["signal"], a["role"]) for a in actions] != list(case.actions)):
        return ["not rehearsed"]
    first, guard, why = actions[0], kinds["spawned"][-1]["pid"], []
    running = {p.get("pid"): p.get("parent") for p in first["processes"] if p.get("state", "Z") != "Z"}
    worker = first["roles"].get("worker")
    launching = first["word"] == "armed"
    if (first["signal"] and (guard not in running or first["pid"] not in running or not launching and worker not in running
                             or case.worker == "stubborn" and not launching and worker not in running.values())
            or any(a["signal"] and a["pid"] != a["roles"].get(a["role"], -1) for a in actions)):
        why.append("nothing to stop")
    if any(said["word"] is None for said in kinds["said"]):
        why.append("unknown output")
    if case.guard == "guard.py" and [s["pid"] for s in kinds["said"] if s["word"] == "armed"] != [guard]:
        why.append("not armed")
    if any(b["t"] < a["t"] for a, b in zip(events, events[1:])):
        why.append("wrong clock")  # these lines have one writer
    if len(empty) != 1 or empty[0] is not events[-1] or empty[0]["processes"]:
        return why + ["not emptied"]
    if kinds["survivors"]:
        why.append("survived")
    elif (over := empty[0]["t"] - first["t"] - case.allowed * 1e9) > 0:
        # The worker may have run on while nobody looked. That is no pass, and no finding about the guard either
        why.append("late" if over > empty[0]["stalled"] else "stalled")
    if empty[0]["last_pid"] != first["last_pid"] and not launching:
        why.append("started again")
    if [r["status"] for r in kinds["reaped"] if r["pid"] == guard] != [case.exit]:
        why.append("wrong exit")
    if case.guard == "guard.py":
        why += account(case, events, kinds["spawned"][-1], first)
    return list(dict.fromkeys(why))  # each once


def made(row, step):
    """Whether synthetic.py writes this row for this step, to the letter."""
    return type(row) is list and row != [] and type(row[0]) is int and json.dumps(row, separators=(",", ":")) == step.replace("NOW", str(row[0]))


def exact(facts, **wanted):
    """Whether an event has a time and these facts, no more and no less. As JSON, because Python takes 1, 1.0 and true for the same."""
    return json.dumps(facts, sort_keys=True) == json.dumps({"t": facts.get("t"), **wanted}, sort_keys=True)


def cause(facts):
    """What a `stopping` says was the cause: a reason, or "reading" if it has a row at a limit instead. None if it says neither or both."""
    if exact(facts, reading=facts.get("reading")):
        return "reading"
    reason = facts.get("reason")
    late = {"row": facts["row"]} if reason == "gap" and "row" in facts else {}  # a row that came too late shows a gap as well
    return reason if type(reason) is str and reason != "reading" and exact(facts, reason=reason, **late) else None


def account(case, events, guard, first):
    """The problems in what guard.py, its keeper and the dummies said. A word that is missing, too many or from somebody else is one.

    Guard and keeper have a socket that the worker does not get, and the kernel tells the two apart. What they have to
    say follows from the case and from README.md, and it has to agree with the drill's own times and with the rows of its source.
    """
    why, launching = [], first["word"] == "armed"
    said = [e for e in events if e["event"] == "said"]
    told, words = ([e for e in said if e["on"] == name] for name in ("events", "words"))
    keeper = next((e["pid"] for e in told if e["word"] == "launched"), None)
    heard = {role: [e for e in told if e["pid"] == pid] for role, pid in (("guard", guard["pid"]), ("keeper", keeper))}
    stops = {role: [e["facts"] for e in heard[role] if e["word"] == "stopping"] for role in heard}

    def differ(found, wanted):
        """Whether these are not the words, in this order. A guard that is killed at launch may have said less."""
        return found != (wanted[:len(found)] if launching else wanted)

    wanted = {"guard": ["armed", "started"] + ["sample"] * bool(case.steps), "keeper": ["launched"]}
    for role, _ in case.stops:
        wanted[role].append("stopping")
    if case.exit >= 0:
        frozen = case.actions[0][2] == "keeper"  # then the guard has to do its part
        wanted["guard" if frozen else "keeper"].append("killing" if frozen else "stopped")
        wanted["guard"].append("released")
        if "released" not in [e["word"] for e in heard["guard"]]:
            why.append("not released")
    for role in heard:
        spoken = [e["word"] for e in heard[role]]
        spoken = [word for word, last in zip(spoken, [None, *spoken]) if (word, last) != ("sample", "sample")]  # many in a row are one
        if differ(spoken, wanted[role]):
            why.append("wrong events")
    if len(heard["guard"]) + len(heard["keeper"]) != len(told):
        why.append("wrong events")  # some are from nobody that we know
    speakers = {e["pid"] for e in words}
    if (differ([e["word"] for e in words], ["ready"] + ["done"] * (case.worker in ("work", "leave"))) or any(e["facts"] for e in words)
            or len(speakers) > 1 or speakers & {guard["pid"], keeper} or len(told) + len(words) != len(said)):
        why.append("unknown output")
    if any([cause(facts) for facts in stops[role]] != [reason for who, reason in case.stops if who == role] for role in stops):
        why.append("wrong stop")
    if not all(type(e["facts"].get("t")) is int and events[0]["t"] <= e["facts"]["t"] <= e["t"] for e in told):
        return why + ["wrong clock"]  # everything below needs these times

    facts = {"armed": {"limit": float(case.limit), "grace": float(case.grace)}, "launched": {"command": guard["command"][-5:]},
             "stopped": dict(zip(("exit", "forced", "left"), ENDS[case.worker]))}
    problems = {"armed": "wrong launch", "launched": "wrong launch", "stopped": "wrong end"}
    why += [problems.get(e["word"], "wrong events") for e in told
            if e["word"] not in ("stopping", "sample") and not exact(e["facts"], **facts.get(e["word"], {}))]

    # When each thing was first said to have happened. The first of two reasons is the one that has to come before the end
    when = {}
    for e in told:
        when[e["word"]] = min(e["facts"]["t"], when.get(e["word"], e["facts"]["t"]))
    orders = [[when[word] for word in ("armed", "launched", "stopping", "killing", "stopped", "released") if word in when]]
    orders += [[e["facts"]["t"] for e in heard[role]] for role in heard]  # nobody goes back in time
    # Only `stubborn` is ever stopped here, and it uses up all of GRACE
    hasty = case.stops and when.get("stopped", when.get("killing", math.inf)) - when.get("stopping", 0) < case.grace * 1e9
    if hasty or any(times != sorted(times) for times in orders):
        why.append("wrong order")

    rows = [e["facts"].get("row") for e in told if e["word"] == "sample"]
    if bool(rows) != bool(case.steps):
        return why + ["telemetry"]
    if rows and not credible(case, told, when, first):
        return why + ["misread"]
    # A cause has to be there before the stop. The guard counts LIMIT from its own start, the keeper from the launch
    began = first["t"] if first["word"] == "ready" else 0
    due = {("guard", "limit"): when.get("armed", 0) + case.limit * 1e9, ("keeper", "limit"): when.get("launched", 0) + case.limit * 1e9,
           ("guard", "gap"): rows[-1][0] + BOUND * 1e9 if rows else 0}
    if any(facts["t"] < max(began, due.get((role, cause(facts)), 0)) for role in stops for facts in stops[role]):
        why.append("wrong stop")
    return why


def credible(case, told, when, first):
    """Whether the guard reported what the source wrote, once that was written, without a hole from before the launch until the stop or the end."""
    def real(row, step, since, facts):
        return made(row, step) and since <= row[0] <= facts["t"]

    samples, stops = ([e["facts"] for e in told if e["word"] == word] for word in ("sample", "stopping"))
    if not all(exact(facts, row=facts.get("row")) and real(facts["row"], case.steps[0], when.get("armed", 0), facts) for facts in samples):
        return False
    times = [facts["row"][0] for facts in samples]
    if times[0] > when.get("launched", times[0]) or first["t"] - times[-1] > BOUND * 1e9:
        return False
    if case.exit == 0 and times[-1] < when.get("stopped", 0):
        return False
    for facts in stops:
        if cause(facts) == "reading":  # from after the signal, or something else tripped
            if not real(facts["reading"], HOT, first["t"], facts):
                return False
            times.append(facts["reading"][0])
        elif cause(facts) == "gap" and "row" in facts and not real(facts["row"], case.steps[0], times[-1] + 1, facts):
            return False
        elif cause(facts) == "ended" and facts["t"] - times[-1] > BOUND * 1e9:  # that would have been a gap before
            return False
    return all(0 < b - a <= BOUND * 1e9 for a, b in zip(times, times[1:]))


def evidence(events):
    """What this case has recorded about the death of a guard or a trip. Evidence for a run on a card needs more, and a real launcher."""
    spoken = [{"event": e["word"], **e["facts"]} for e in events if e["event"] == "said" and e["on"] == "events"]  # guard and keeper
    action, empty = next(e for e in events if e["event"] == "action"), events[-1]
    return {
        "subject": "dummy processes", "simulated": True, "boottime": {"started": events[0]["t"], "finished": empty["t"]},
        "events": [event for event in spoken if event["event"] != "sample"],
        "telemetry": [event["row"] for event in spoken if event["event"] == "sample"],
        "gone": empty["t"], "survivors": len(empty["processes"]),
    } | ({"killed": action["t"]} if action["role"] == "guard" else {})


def main(outside, names):
    count = 0

    def emit(event, **facts):
        nonlocal count
        line = {"n": count, "t": now(), "event": event, **facts}
        count += 1
        print(json.dumps(line), flush=True)
        return line

    facts, refused = isolation(outside)
    emit("isolation", refused=refused, **facts)
    if refused:
        return 2
    emit("run", schema="k80-supervision-drill/3", id=uuid.uuid4().hex, wall=time.time_ns(), subject="dummy processes", telemetry="synthetic",
         clock="CLOCK_BOOTTIME", boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
         tools={name: hashlib.sha256((HERE / name).read_bytes()).hexdigest() for name in ("drill.py", "guard.py", "synthetic.py")},
         kernel=os.uname().release, python=sys.version.split()[0], load=os.getloadavg()[0],
         limit=LIMIT, grace=GRACE, bound=BOUND)
    results, launch, proof = {}, {}, {}
    for name in names or CASES:
        case = CASES[name]
        for attempt in range(1, ATTEMPTS + 1):
            events = observe(name, case, emit, attempt)
            found = judge(case, events)
            if "stalled" not in found:
                break
        at = {e["event"]: e for e in reversed(events)}
        results[name] = {"expected": list(case.expected), "found": found, "attempt": attempt}
        for kind, rehearsed in (("trip", "telemetry: trip"), ("guard_death", "telemetry: guard killed")):
            if name == rehearsed and not found:
                proof[kind] = evidence(events)
        if "action" in at:
            results[name] |= {"ms": round((at["empty"]["t"] - at["action"]["t"]) / 1e6, 2), "stalled_ms": round(at["empty"]["stalled"] / 1e6, 2)}
        if "at launch" in name:
            launch[name] = events[-1]["last_pid"] - events[0]["pid"]  # 0 nothing, 1 the keeper, 2 the worker, 3 its helper
    both = bool(names) or min(launch.values()) < 2 <= max(launch.values())
    good = both and all(r["expected"] == r["found"] for r in results.values())
    emit("verdict", as_expected=good, complete=not names, evidence=proof, launched_before_guard_death=sorted(launch.values()), cases=results, wall=time.time_ns(),
         subject="dummy processes")
    return 0 if good else 1


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["worker", kind]:
            dummy(kind)
        case ["careless", kind, worker]:
            careless(kind, worker)
        case args:  # five namespaces outside, then the names of cases, or none for all
            sys.exit(main(args[:5], args[5:]))
