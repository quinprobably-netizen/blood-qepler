"""Try the coordinator against what must happen. Started by campaign.py, in a PID namespace where nothing else starts.

    drill.py [GROUP...]     all groups by default. `drill.py list` names them

BUILD is the directory of the programs, WORK a new one for the attempts and records.jsonl.

Every attempt starts the coordinator, which starts two workers. They are the real ones, or the real ones behind
stand_in.py. `usual` holds for every attempt, whatever was done to it, and each group adds what its own fault has to
lead to. What the coordinator says is compared with things it never sees: the fake driver's log of each die, the
stand-ins' own times, the processes that are left, and a result worked out here in two ways.

Everything is simulated. No kernel code runs anywhere, and no time in here says anything about a K80.
"""
import ctypes
import hashlib
import json
import os
import random
import re
import resource
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

LAB, BUILD, WORK = Path(__file__).resolve().parent, Path(os.environ["BUILD"]), Path(os.environ["WORK"])
SYSTEM = os.environ.get("LD_LIBRARY_PATH")  # where this machine has its libc
ENV = {"PATH": "/usr/bin", "BUILD": str(BUILD)} | ({"LD_LIBRARY_PATH": SYSTEM} if SYSTEM else {})
FAKE = ENV | {"LD_LIBRARY_PATH": f"{BUILD}/fake" + (f":{SYSTEM}" if SYSTEM else "")}
sys.path.insert(0, str(LAB))
import panels  # noqa: E402

CUTS = [(2, 3328), (2, 3405), (8, 512), (8, 423)]
TOTAL = {2: 6656, 8: 845}
MANIFEST = json.loads((LAB / "manifest.json").read_text())["cases"]
BUS = [131, 132]  # the fake's
LAUNCH = 21  # the first call after GO, of 29
SECOND = 10**9
tally, attempts, log, group, foreign = {}, 0, None, "", False


def check(ok, what):
    passed, total = tally.get(group, (0, 0))
    tally[group] = (passed + bool(ok), total + 1)
    if not ok:
        print(f"FAIL {group}: {what}", flush=True)
    return ok


# The result, from the reviewed fixture and once more in whole numbers, without a floating-point unit.

def exact(whole, fours, count):
    def number(bits):
        size = (bits & 0x7FFFFF | (0x800000 if bits >> 23 & 255 else 0)) << max((bits >> 23 & 255) - 1, 0)
        return -size if bits >> 31 else size

    def bits(size, negative):
        size, shift = abs(size), max(abs(size).bit_length() - 24, 0)
        kept, rest = size >> shift, size & ((1 << shift) - 1)
        if shift and (rest << 1, kept & 1) > (1 << shift, 0):
            kept += 1  # above half a step, or at half a step and odd
        if kept >> 24:
            kept, shift = kept >> 1, shift + 1
        return negative << 31 | (kept if kept < 0x800000 else kept - 0x800000 + ((shift + 1) << 23))

    lanes = 4 * fours
    values = struct.unpack(f"<{lanes * count}I", whole)
    out = list(values[:lanes])
    for panel in range(1, count):
        for lane in range(lanes):
            a, b = out[lane], values[panel * lanes + lane]
            total = number(a) + number(b)
            out[lane] = bits(total, total < 0 or (total == 0 and a >> 31 and b >> 31))
    return struct.pack(f"<{lanes}I", *out)


def hard(count):
    """Halves of the last place, tiny numbers, both zeros and sums that cancel. Always finite."""
    r, lanes = random.Random(count), 4 * TOTAL[count]
    first = [r.getrandbits(31) % (200 << 23) | r.getrandbits(1) << 31 for _ in range(lanes)]
    whole = list(first)
    for _ in range(count - 1):
        for a in first:
            e = a >> 23 & 255
            half = (e - 24) << 23 if e > 24 else 1  # half a step of `a`
            whole.append(r.choice([half, half | 1, half | 1 << 31, a ^ 1 << 31, a, r.getrandbits(23), 0, 1 << 31, r.getrandbits(31) % (200 << 23)]))
    return struct.pack(f"<{len(whole)}I", *whole)


class Input:
    def __init__(self, count, kind):
        self.path = WORK / f"{kind}{count}"
        self.whole = hard(count) if kind == "hard" else subprocess.run([BUILD / "input", str(count)], env=FAKE, capture_output=True, check=True).stdout
        self.path.write_bytes(self.whole)
        self.digest = hashlib.sha256(self.whole).hexdigest()
        self.want = panels.reference(self.whole, TOTAL[count], count)
        assert self.want == exact(self.whole, TOTAL[count], count), "the two references differ"


class Calls:
    """The fake driver's log of one die."""

    def __init__(self, path):
        lines = path.read_text().splitlines() if path.exists() else []
        end = re.fullmatch(r"exit calls=(\d+) launches=(\d+) misuse=(\d+) left=(\d+)", lines[-1]) if lines else None
        self.end = tuple(map(int, end.groups())) if end else None
        self.lines = len(lines)
        self.launches = self.end[1] if self.end else sum("cuLaunchKernel" in line for line in lines)


    def gave_back(self):
        """It has ended by itself with nothing left, or has never called the driver."""
        return self.end[3] == 0 if self.end else self.lines == 0


def processes():
    return [int(name) for name in os.listdir("/proc") if name.isdigit()]


def others():
    """Every process here that wasn't there before the first attempt. The dead ones that were handed to this drill are waited
    for, so that `largest` counts them too."""
    for pid in processes():
        if pid not in BEFORE:
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass
    return [pid for pid in processes() if pid not in BEFORE]


def alone(patience=1.0):
    end = time.monotonic() + patience
    while others() and time.monotonic() < end:
        time.sleep(0.002)
    return not others()


def largest():
    """MiB of the largest process that has ended below this one."""
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024


def now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class Try:
    """One start of the coordinator, and what is there afterwards."""

    def __init__(self, name, cut=2, die=0, does=None, fault=None, attribute=None, limit=4000, reserve=1000, kind="reference", trip="",
                 poke=None, args=None, worker=None, escapes=False, heard=True, usual=True, before=None):
        global attempts
        attempts += 1
        assert not foreign, "two_sh starts programs that aren't ours, so no memory limit holds behind it"
        self.name, self.die, self.limit, self.escapes = f"{name} (cut {cut}, first half on die {die})", die, limit, escapes
        self.count, first = CUTS[cut]
        self.fours = {die: first, 1 - die: TOTAL[self.count] - first}
        self.input = INPUTS[self.count, kind]
        self.folder = WORK / f"{attempts:04}"
        self.folder.mkdir()
        self.out = self.folder / "out"
        if before:
            before(self)
        plan = [{"does": (does or {}).get(d, []), "env": {}} for d in (0, 1)]
        for d, text in (fault or {}).items():
            plan[d]["env"]["FAKE_CUDA_FAULT"] = text
        for d, text in (attribute or {}).items():
            plan[d]["env"]["FAKE_CUDA_ATTRIBUTE"] = text
        env = ENV | {"STAND_IN": json.dumps(plan), "TRACE": str(self.folder)}
        if trip:
            env |= {"LD_PRELOAD": str(BUILD / "trip.so"), "TRIP": trip}
        command = [BUILD / "pair", worker or LAB / "stand_in.py", self.input.path, self.count, first, die, limit, reserve, self.out]
        if args:
            command = args(command)
        if not heard:
            reader, unread = os.pipe()
            os.close(reader)
        began = time.monotonic()
        self.process = subprocess.Popen(list(map(str, command)), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if heard else unread, stderr=subprocess.PIPE)
        if poke:
            poke(self)
        try:
            self.stdout, self.stderr = self.process.communicate(timeout=limit / 1000 + 5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.stdout, self.stderr = self.process.communicate()
            check(False, f"{self.name}: the coordinator never ended")
        self.wall = time.monotonic() - began
        if not heard:
            os.close(unread)
            self.stdout = b""
        self.status = self.process.returncode
        self.settled = alone(0.02 if escapes else 1.0)
        self.logs = [Calls(self.folder / f"die{d}") for d in (0, 1)]
        self.launches = tuple(one.launches for one in self.logs)
        self.honest = [one for die, one in enumerate(self.logs) if die not in (fault or {})]  # nothing is wrong with these dies
        result = self.out / "result"
        self.result = result.read_bytes() if result.exists() else None
        self.record = json.loads(self.stdout) if self.stdout.endswith(b"\n") and self.stdout.count(b"\n") == 1 else None
        if self.record:
            self.verdict, self.faults = self.record["verdict"], self.record["faults"]
            self.halves = {half["die"]: half for half in self.record["halves"]}
        if log:
            log.write(json.dumps({"group": group, "name": self.name, "status": self.status, "wall_ms": round(self.wall * 1000, 1),
                                  "launches": self.launches, "record": self.record, "stderr": self.stderr.decode("utf-8", "replace")[-300:]}) + "\n")
        if usual:
            self.usual()

    def check(self, ok, what):
        return check(ok, f"{self.name}: {what}" + ("" if ok else f" | {self.stdout.decode('utf-8', 'replace')[-1500:]} {self.stderr.decode('utf-8', 'replace')[-600:]}"))

    def limits(self):
        """What holds even if nobody was left to write a record."""
        self.check(self.settled or self.escapes, f"processes left: {others()}")
        self.check(self.result in (None, self.input.want), "wrong bits")
        self.check(largest() < 64, "more than 64 MiB in one process")
        self.check(all(one.end is None or one.end[2] == 0 for one in self.honest), "misuse of the driver")

    def stamps(self, die):
        """What the stand-in of a die has done, and when."""
        return [(int(at), what) for at, what in (line.split(" ", 1) for line in (self.folder / f"times{die}").read_text().splitlines())]

    def usual(self):
        """What holds for every attempt that got as far as starting workers."""
        self.limits()
        if not self.check(self.record is not None, f"no record, status {self.status}"):
            return
        r, committed = self.record, self.verdict == "committed"
        self.check(self.status == {"committed": 0, "stuck": 3}.get(self.verdict, 1), f"status {self.status}")
        self.check((self.result is not None) == committed, "the file doesn't agree with the verdict")
        self.check(os.listdir(self.out) == ["result"] * committed, f"in the directory: {os.listdir(self.out)}")
        self.check(r["result"] == (hashlib.sha256(self.result).hexdigest() if committed else ""), "names another result")
        self.check(r["input"] == self.input.digest, "names another input")
        self.check(committed != bool(self.faults), "a verdict without a reason, or against one")
        self.check(all(f["after"] <= f["by"] for f in self.faults) and [f["by"] for f in self.faults] == sorted(f["by"] for f in self.faults), "faults out of order")
        self.check(r["ordered"] == (len(self.faults) < 2 or self.faults[0]["by"] <= self.faults[1]["after"]), "wrong about the order")
        self.check(r["over"] <= r["until"] + 1.2 * SECOND, "over too late")
        self.check(not r.get("alive") or self.verdict == "stuck", "a process is alive, and it isn't stuck")
        if committed:
            self.check(self.launches == (1, 1) and r["over"] >= max(h["exit_at"] for h in self.halves.values()) and all(
                h["exit"] == "status 0" and h["go"] and not h["stderr"] for h in self.halves.values()), "committed something unfinished")
            self.check(all(one.end == (29, 1, 0, 0) for one in self.honest), f"driver logs {[one.end for one in self.logs]}")
        if r["halves"]:
            gone = [h for h in self.halves.values() if h["go_at"]]
            ready = [h["ready_at"] for h in self.halves.values()]
            self.check(not gone or all(ready) and max(ready) <= min(h["go_at"] for h in gone), "GO before both were ready")
            self.check(all(h["go"] or not self.launches[die] for die, h in self.halves.items()), "a launch without GO")
            # Nobody with GO is killed before the deadline. What a worker leaves behind has a second.
            self.check(all(not h["killed"] or h["killed_at"] >= r["until"] or (h["exit_at"] and h["exit_at"] + 0.99 * SECOND <= h["killed_at"])
                           for h in gone), "killed after GO")

    def is_(self, verdict, who=None, what="", go=None, launches=None, killed=None):
        """`who` is a die, or "pair". `what` can be several, any of which will do. The rest is for die 0 and die 1."""
        if not self.record:
            return
        first = self.faults[0] if self.faults else {"who": None, "what": ""}
        self.check(self.verdict == verdict, f"{self.verdict} instead of {verdict}")
        self.check(first["who"] == (f"die {who}" if type(who) is int else who) and any(w in first["what"] for w in ([what] if type(what) is str else what)), f"the first fault is not '{what}' of {who}")
        if go is not None:
            self.check(tuple(self.halves[d]["go"] for d in (0, 1)) == go, f"GO is not {go}")
        if launches is not None:
            self.check(self.launches == launches, f"launches {self.launches} instead of {launches}")
        if killed is not None:
            self.check(tuple(self.halves[d]["killed"] for d in (0, 1)) == killed, f"killed is not {killed}")


NONE, BOTH = (False, False), (True, True)
UNTAKEN = "it did not take its input"


def only(die, yes=True, no=False):
    return (yes, no) if die == 0 else (no, yes)


def ready_line(t_cut, die, first_die, kind="reference"):
    """What an honest worker would say."""
    count, first = CUTS[t_cut]
    start, fours = (0, first) if die == first_die else (first, TOTAL[count] - first)
    return json.dumps({"domain": 0, "bus": BUS[die], "device": 0, "count": count, "from": start, "fours": fours, "input": INPUTS[count, kind].digest},
                      separators=(",", ":"))


def cuts():
    """Every cut, on either die first, with the reference input and with a hard one. The real workers, untouched."""
    for cut, (count, first) in enumerate(CUTS):
        for die in (0, 1):
            for kind in ("reference", "hard"):
                t = Try(f"{kind} input", cut, die, kind=kind)
                t.is_("committed", go=BOTH, launches=(1, 1), killed=NONE)
                t.check(t.result == t.input.want, "not the reference")
                t.check([(h["die"], h["from"], h["fours"], h["address"]) for h in t.record["halves"]] ==
                        [(die, 0, first, f"0:{BUS[die]}:0"), (1 - die, first, TOTAL[count] - first, f"0:{BUS[1 - die]}:0")], "other halves")
        joined = [c["output_sha256"] for c in MANIFEST.values() if c.get("output_bytes") == 16 * TOTAL[count] and "output_sha256" in c]
        check(hashlib.sha256(INPUTS[count, "reference"].want).hexdigest() in joined, f"{count} panels: not the independent digest {joined}")


def rounds():
    """One request after the other, each with new processes, and nothing of one shows up in the next."""
    for i in range(16):
        t = Try(f"round {i}", (i * 3) % 4, i // 2 % 2, kind="hard" if i % 2 else "reference")
        t.is_("committed", go=BOTH, launches=(1, 1), killed=NONE)
        if i % 4 == 3:  # a bad one in between
            Try(f"round {i}, broken", (i * 3) % 4, does={i // 4 % 2: ["dies go"]}).is_("rejected", i // 4 % 2, "signal 9")


def refusals():
    """Every one of the 29 driver calls fails, on either die."""
    for die in (0, 1):
        for call in range(1, 30):
            t = Try(f"call {call} refused on die {die}", die=call % 2, fault={die: f"{call} refuse 999"})
            t.is_("rejected", die, go=NONE if call < LAUNCH else BOTH, killed=NONE)
            t.check(t.launches[1 - die] == (call >= LAUNCH), "the other die")
            t.check(t.logs[1 - die].gave_back(), "the other die has something left")


def surprises():
    """Every call lies: it reports a failure after it has worked, or success without having worked, or leaves out a byte."""
    seen = {}
    for die in (0, 1):
        for call in range(1, 30):
            for mode in ("late 999", "hollow 0", "skip 5"):
                t = Try(f"call {call} {mode} on die {die}", die=die, fault={die: f"{call} {mode}"})
                seen[t.verdict] = seen.get(t.verdict, 0) + 1
                if mode == "late 999":
                    t.is_("rejected", die)
                if mode == "hollow 0" and call in (LAUNCH, LAUNCH + 1):
                    t.is_("rejected", go=BOTH, who="pair" if t.faults and t.faults[0]["who"] == "pair" else die)
    # A free that says it has worked and hasn't can't be seen from outside. The end of the worker returns the memory.
    print(f"surprises: {seen}, and never a wrong bit", flush=True)


def hangs():
    """Every call never returns, on either die."""
    for die in (0, 1):
        for call in range(1, 30):
            t = Try(f"call {call} hangs on die {die}", die=call % 2, fault={die: f"{call} hang 0"}, limit=1500, reserve=900)
            early = call < LAUNCH
            t.is_("late", "pair" if early else die, f"die {die} was not ready in time" if early else "it did not end in time", go=NONE if early else BOTH, killed=only(die))
            t.check(t.launches[1 - die] == (not early), "the other die")
            t.check(t.logs[1 - die].gave_back(), "the other die has something left")


def identity():
    """The two workers have to be on different dies, by PCI address."""
    for attribute in ("33 131", "33 131;34 0;50 0"):
        Try("one die twice", attribute={1: attribute}).is_("rejected", "pair", "both halves are on the die at 0:131:0", go=NONE, launches=(0, 0), killed=NONE)
    for attribute in ("33 131;34 1", "33 131;50 1"):
        Try(f"a die that differs in one part of the address ({attribute})", attribute={1: attribute}).is_("committed", go=BOTH)
    # Really one die, and one worker's line says something else on its way. The other one compares it with its own.
    t = Try("one die twice, and a line that hides it", attribute={1: "33 131"}, does={1: ['ready with {"bus":140}']})
    t.is_("rejected", 1, go=BOTH, launches=(1, 0))
    for half in (0, 1):
        t = Try("GO is changed on its way", die=half, does={half: ["flip go"]})
        t.is_("rejected", half, go=BOTH, launches=only(half, 0, 1))


def inputs():
    """The digest is this coordinator's own. Two workers that agree with each other aren't enough."""
    for cut in (0, 3):
        for die in (0, 1):
            Try("another input for one", cut, does={die: ["flip input"]}).is_("rejected", die, "READY with another input", go=NONE, launches=(0, 0), killed=NONE)
        t = Try("the same wrong input for both", cut, does={0: ["flip all"], 1: ["flip all"]})
        one = 1 if t.record and t.faults and t.faults[0]["who"] == "die 1" else 0  # whichever was ready first
        t.is_("rejected", one, "READY with another input", go=NONE, launches=(0, 0), killed=NONE)
    # Then the worker waits for the rest, and nobody has it.
    Try("a byte is lost on the way", does={1: ["short input"]}, limit=1500, reserve=900).is_("late", "pair", "die 1 was not ready in time", go=NONE, launches=(0, 0))


def ready():
    """READY is one exact line, about this half, and nothing comes behind it."""
    malformed = ["spaced", "crlf", "padded", "extra", "less", "again", "text", "string", "bytes", "blank", "endless", "order", "negative", "large"]
    for i, how in enumerate(malformed):
        Try(f"READY {how}", die=i % 2, does={i // 2 % 2: [f"ready as {how}"]}).is_("rejected", i // 2 % 2, "a malformed READY", go=NONE, launches=(0, 0), killed=NONE)
    Try("READY twice", does={0: ["ready as twice"]}).is_("rejected", 0, "it spoke before GO", go=NONE, launches=(0, 0))
    Try("READY without its end, and the worker leaves", does={1: ["ready as unended", "leaves ready 0"]}).is_("rejected", 1, "a READY that is cut short", go=NONE, launches=(0, 0))
    Try("READY without its end, and the worker waits", does={1: ["ready as unended"]}, limit=1500, reserve=900).is_("late", "pair", "die 1 was not ready in time", go=NONE, launches=(0, 0))
    Try("a word behind READY", does={0: ["says ready x"], 1: ["waits read 0.2"]}).is_("rejected", 0, "it spoke before GO", go=NONE, launches=(0, 0))
    Try("a word behind READY, just when the other one gets ready", does={0: ["waits ready 0.1", "says ready x"], 1: ["waits read 0.05"]}, trip="ready 2 sleep 400").is_(
        "rejected", 0, "it spoke before GO", go=NONE, launches=(0, 0))
    Try("a word on stderr behind READY", does={0: ["warns ready oops"], 1: ["waits read 0.2"]}).is_("rejected", 0, "it said oops", go=NONE, launches=(0, 0))
    for die in (0, 1):
        for first in (0, 1):
            for act, done, what in (("mute ready", "muted", "it closed its stdout before GO"), ("deaf ready", "deafed", "it closed its stdin before GO")):
                Try(f"die {die}: {act}, while the other one gets ready", die=first, does={die: [act, "waits ready 0.6"], 1 - die: [f"after staged {done}", "waits staged 0.3"]}).is_(
                    "rejected", die, what, go=NONE, launches=(0, 0), killed=NONE)
        # So shortly before that it could still be ending. It gets no GO while that is open.
        for act, done, what in (("mute ready", "muted", "it closed its stdout before GO"), ("deaf ready", "deafed", "it closed its stdin before GO")):
            for ms in (20, 50, 80):
                t = Try(f"die {die}: {act}, and a moment later the other one gets ready ({ms} ms)", does={die: ["after staged staged", act, "waits ready 0.6"], 1 - die: [f"after staged {done}", f"waits staged {ms / 1000}"]})
                t.is_(
                    "rejected", die, what, go=NONE, launches=(0, 0), killed=NONE)
                closed = next(at for at, event in t.stamps(die) if event == done)
                sent = next(at for at, event in t.stamps(1 - die) if event == "sent READY")
                t.check(0 <= sent - closed < SECOND // 10, "peer READY missed the close window")
        # Right behind the last look but one.
        for act, what in (("mute ready", "it closed its stdout before GO"), ("deaf ready", "it closed its stdin before GO"), ("says ready x", "it spoke before GO"),
                          ("warns ready oops", "it said oops"), ("leaves ready 0", "it ended with status 0 before GO")):
            Try(f"die {die}: {act}, right before the first GO", does={die: ["waits ready 0.2", act, "waits ready 0.6"]}, trip="ask 1 sleep 500").is_(
                "rejected", die, what, go=NONE, launches=(0, 0), killed=NONE)
    for facts in ('{"from":1}', '{"fours":3327}', '{"count":8}', '{"from":3328}'):
        Try(f"READY with {facts}", 0, does={0: [f"ready with {facts}"]}).is_("rejected", 0, "READY for another slice", go=NONE, launches=(0, 0))
    Try("READY with another digest", does={1: ['ready with {"input":"' + "0" * 64 + '"}']}).is_("rejected", 1, "READY with another input", go=NONE, launches=(0, 0))
    line = ready_line(0, 0, 0)
    Try("the right READY from a worker that has read nothing", 0, does={0: [f"says first {line}\\n", "hangs first"]}).is_(
        "rejected", 0, "READY before it had its input", go=NONE, launches=(0, 0))
    # So the pipe is empty, and only the coordinator knows that it has more to send.
    Try("the right READY before any input was sent", 0, does={0: [f"says first {line}\\n", "hangs first"]}, limit=1500, reserve=900, trip="input 0 fail 11").is_(
        "rejected", 0, "READY before it had its input", go=NONE, launches=(0, 0))
    # The pipe has taken all of the input, and the worker only half of it.
    Try("the right READY from a worker that stops reading", 3, does={0: ["waits middle 0.2", f"says middle {ready_line(3, 0, 0)}\\n", "hangs middle"]}).is_(
        "rejected", 0, "READY before it had its input", go=NONE, launches=(0, 0), killed=(True, False))


def peers():
    """One worker is slow, stops, dies or leaves, at every point. The other one is neither held up nor killed."""
    early, late = ("first", "middle", "read", "ready"), ("go", "done", "half", "last")
    for i, point in enumerate(early + late):
        for die in (0, 1):
            before, first, other = point in early, (die + i) % 2, {1 - die: ["waits read 0.3"]} if point == "ready" else {}
            go, launched = (NONE if before else BOTH), int(point in late[1:])
            for act, text in (("dies", "signal 9"), ("leaves", "status 0")):
                t = Try(f"die {die} {act} at {point}", die=first, does={die: [f"{act} {point} 0"], **other})
                if (act, point) == ("leaves", "last"):
                    t.is_("committed", go=BOTH)
                else:
                    ended = "a result that is cut short" if act == "leaves" and not before else f"it ended with {text}"
                    t.is_("rejected", die, (ended, UNTAKEN) if point in ("first", "middle") else ended, go=go, launches=only(die, launched, int(not before)), killed=NONE)
            for act in ("hangs", "stops"):
                t = Try(f"die {die} {act} at {point}", die=first, does={die: [f"{act} {point}"]}, limit=1500, reserve=900)
                # Behind its READY a worker that hangs looks like one that waits. It gets GO, and that is the last it does.
                gone = not before or point == "ready"
                t.is_("late", die if gone else "pair", "it did not end in time" if gone else f"die {die} was not ready in time", go=BOTH if gone else NONE,
                      launches=only(die, launched, int(gone)), killed=only(die))
                t.check(t.halves[1 - die]["ready_at"] and (not gone or t.halves[1 - die]["exit"] == "status 0"), "the other one was held up")
    for die in (0, 1):
        for point in early + late:
            Try(f"die {die} takes its time at {point}", die=die, does={die: [f"waits {point} 0.25"]}).is_("committed", go=BOTH, launches=(1, 1), killed=NONE)


def patience():
    """A die that may be running a kernel gets all of its time, although the result is lost already."""
    for die in (0, 1):
        for name, trip, act, verdict, who, what in (("the other one fails", "", ["leaves go 3"], "rejected", 1 - die, "it ended with status 3"),
                                                    ("it is told to stop", "go 2 kill 15", [], "stopped", "pair", "told to stop")):
            t = Try(f"die {die} works for 1.5 s, and {name}", die=die, does={1 - die: act, die: ["waits go 1.5"]}, trip=trip)
            t.is_(verdict, who, what, go=BOTH, launches=only(die, 1, int(not act)), killed=NONE)
            t.check(t.halves[die]["exit"] == "status 0" and t.halves[die]["exit_at"] - t.halves[die]["go_at"] > 1.4 * SECOND, "it was not left to finish")
    # An end that is noticed late is no fault, and neither are the pipes that are read after it.
    Try("both end during a pause", does={d: ["waits go 0.3"] for d in (0, 1)}, trip="nap 20 sleep 1700").is_("committed", go=BOTH, launches=(1, 1), killed=NONE)
    Try("both end during a pause, and so does the time", does={d: ["waits go 0.3"] for d in (0, 1)}, limit=1500, reserve=900, trip="nap 20 sleep 1700").is_(
        "late", "pair", "the result was written too late", go=BOTH, launches=(1, 1), killed=NONE)
    # Without GO there is nothing to wait for.
    t = Try("a die without GO", does={0: ["warns read oops"], 1: ["hangs first"]})
    t.is_("rejected", 0, "it said oops", go=NONE, launches=(0, 0), killed=(False, True))
    t.check(t.wall < 2, "it waited longer than a second")


def results():
    """A result counts if it is complete, alone, the one that was named, from a worker that ended well, and right."""
    wrong = {"flipped": "not the one named", "last": "not the one named", "short": "cut short", "shorter": "cut short", "longer": "more than its result",
             "trailed": "more than its result", "much": "more than its result", "headless": "cut short", "heading": "not the one named", "none": "cut short",
             "twice": "more than its result"}
    for i, (how, what) in enumerate(wrong.items()):
        t = Try(f"result {how}", 1 + i % 3, i % 2, does={i // 2 % 2: [f"result as {how}"]})
        t.is_("rejected", i // 2 % 2, what, go=BOTH, launches=(1, 1), killed=NONE)
    for cut in range(4):
        for die in (0, 1):
            Try("result flipped and named again", cut, die, does={cut % 2: ["result as rehashed"]}).is_("rejected", "pair", "not the reference: 1 wrong bits", go=BOTH, launches=(1, 1))
    # Named again, so only the reference can tell.
    for how in ("last rehashed", "turned", "zeros", "nan"):
        Try(f"result {how}", does={1: [f"result as {how}"]}).is_("rejected", "pair", "not the reference", go=BOTH, launches=(1, 1))
    for die in (0, 1):
        for status in (1, 3, 255):
            Try(f"the right result and status {status}", does={die: [f"ends with {status}"]}).is_("rejected", die, f"it ended with status {status}", go=BOTH, launches=(1, 1))
        Try("the right result and a word on stderr", does={die: ["warns last oops"]}).is_("rejected", die, "it said oops", go=BOTH, launches=(1, 1))


def leftovers():
    """Processes that a worker leaves behind, and workers that never stop talking."""
    for die in (0, 1):
        t = Try("a helper holds the pipes", does={die: ["left last holds"]})
        t.is_("late", die, "something it left behind holds its pipes", go=BOTH)
        t.check(t.wall < 2.5, "waited for the helper until the deadline")
        Try("it is gone behind READY, and a helper holds the pipes", does={die: ["left ready holds", "leaves ready 0"], 1 - die: ["waits read 0.3"]}).is_(
            "rejected", die, "it ended with status 0 before GO", go=NONE, launches=(0, 0))
        Try("a helper in the group", does={die: ["left last closes"]}).is_("committed", go=BOTH)
        Try("a helper in the group before GO", does={die: ["left read closes", "leaves read 0"]}).is_("rejected", die, "before GO", go=NONE, launches=(0, 0))
        Try("it floods stdout before GO", does={die: ["floods read"]}).is_("rejected", die, "a malformed READY", go=NONE, launches=(0, 0), killed=only(die))
        Try("it floods stderr before GO", does={die: ["floods read 2"]}).is_("rejected", die, "it said", go=NONE, launches=(0, 0), killed=only(die))
        Try("it floods stderr after GO", does={die: ["floods done 2"]}, limit=1500, reserve=900).is_("rejected", die, "it said", go=BOTH, launches=(1, 1), killed=only(die))
        Try("it floods stdout after GO", does={die: ["floods done"]}, limit=1500, reserve=900).is_("rejected", die, "more than its result", go=BOTH, launches=(1, 1), killed=only(die))
        for kind, what in (("holds", "holds its pipes"), ("closes", "closes its pipes"), ("away", "holds its pipes in another session"), ("escapes", "closes its pipes in another session")):
            t = Try(f"die {die} leaves a helper that {what}, and the other one works on", does={die: [f"left last {kind}"], 1 - die: ["waits go 2.5"]})
            if kind in ("holds", "away"):
                t.is_("late", die, "something it left behind holds its pipes", go=BOTH, launches=(1, 1))
            else:
                t.is_("committed", go=BOTH)
            beats = (t.folder / f"beats{die}").read_text().split("\n")
            t.check(t.halves[1 - die]["exit"] == "status 0" and int(beats[-2]) < t.halves[die]["exit_at"] + 1.3 * SECOND < t.halves[1 - die]["exit_at"], "the helper stayed for the other one")
        # Nothing can be done here about a helper that outlives SIGKILL. The record says so.
        t = Try("a helper that cannot be killed", does={die: ["left last holds"]}, trip="end 0 drop 0", escapes=True)
        t.is_("stuck", die, "something it left behind holds its pipes", go=BOTH)
        t.check(len(others()) == 1 and t.record.get("alive") == others(), "it doesn't say who is alive")
        for pid in others():
            os.kill(pid, signal.SIGKILL)
        check(alone(), "the stray stays")
    # Nor about a worker that does. It isn't waited for, and nothing says it's gone.
    for die in (0, 1):
        t = Try("a worker that cannot be killed", does={die: ["hangs first"]}, limit=1500, reserve=900, trip="end 1 drop 0", escapes=True)
        t.is_("stuck", "pair", f"die {die} was not ready in time", go=NONE, launches=(0, 0), killed=only(die))
        t.check(t.halves[die]["exit"] == "" and len(others()) == 1 and t.record.get("alive") == others(), "it says that the worker is gone, or it is")
        for pid in others():
            os.kill(pid, signal.SIGKILL)
        check(alone(), "the stray stays")


def pipes():
    """Short writes, and pipes that nobody reads any more."""
    for cut in (0, 3):
        t = Try("slow readers", cut, does={0: ["slow input"], 1: ["slow input"]})
        t.is_("committed", go=BOTH)
        t.check(all(h["writes"] > 212992 // 65536 for h in t.halves.values()) if cut == 0 else True, "no short writes")
        t = Try("a kernel that takes 1000 bytes at a time", cut, trip="input 0 short 1000")
        t.is_("committed", go=BOTH)
        t.check(all(h["writes"] == -(-len(t.input.whole) // 1000) for h in t.halves.values()), "other writes")
    for die in (0, 1):
        t = Try(f"die {die} reads nothing", 0, does={die: ["hangs first"]}, limit=1500, reserve=900)
        t.is_("late", "pair", f"die {die} was not ready in time", go=NONE, launches=(0, 0), killed=only(die))
        t.check(t.halves[1 - die]["ready_at"] and t.halves[1 - die]["ready_at"] - t.record["began"] < 0.5 * SECOND, "the other one was held up")
    Try("its input is refused", 0, trip="input 1 fail 5").is_("rejected", 0, "it did not take its input", go=NONE, launches=(0, 0), killed=NONE)
    Try("it closes its stdin in the middle", 0, does={1: ["deaf middle", "hangs middle"]}).is_("rejected", 1, "it did not take its input", go=NONE, launches=(0, 0))
    # Whoever has asked for this is gone. The result is there all the same, and the exit status says so.
    t = Try("nobody reads the record", heard=False, usual=False)
    t.check(t.status == 0 and t.result == t.input.want and t.settled, f"status {t.status}")
    # The first GO goes to the die with the first half.
    Try("no room for the first GO", trip="go 1 fail 11").is_("rejected", 0, "it did not take GO", go=NONE, launches=(0, 0), killed=NONE)
    Try("a part of the first GO", trip="go 1 short 10").is_("rejected", 0, "it did not take GO", go=(True, False), launches=(0, 0), killed=NONE)
    Try("no room for the second GO", trip="go 2 fail 11").is_("rejected", 1, "it did not take GO", go=(True, False), launches=(1, 0), killed=NONE)
    Try("a part of the second GO", trip="go 2 short 10").is_("rejected", 1, "it did not take GO", go=BOTH, launches=(1, 0), killed=NONE)


def clock():
    """One deadline. It is looked at before each GO and before the result appears, and it goes on while a machine sleeps."""
    leap = 3400  # of 4000, and the last 1000 are for what comes after GO
    Try("time runs out before the first GO", trip=f"ready 2 leap {leap}").is_("late", "pair", "no GO: too late", go=NONE, launches=(0, 0), killed=NONE)
    for first in (0, 1):
        Try("time runs out between the two", die=first, trip=f"go 1 leap {leap}").is_("late", "pair", "no GO: too late", go=only(first), launches=only(first, 1, 0), killed=NONE)
    Try("the reserve is used after both", trip=f"go 2 leap {leap}").is_("committed", go=BOTH)
    Try("time runs out before the result appears", trip="sync 1 leap 4000").is_("late", "pair", "the result was written too late", go=BOTH, launches=(1, 1), killed=NONE)
    # What came first counts, and not what is looked at first.
    Try("the time for GO is up, and then a worker fails, both during a pause", does={0: ["waits ready 0.8", "warns ready a"]}, limit=1500, reserve=900, trip="ready 2 sleep 1100").is_(
        "late", "pair", "no GO: too late", go=NONE, launches=(0, 0))
    Try("the time is up, and then a worker fails, both during a pause", does={0: ["waits go 1.7", "warns go a"]}, limit=1500, reserve=900, trip="nap 50 sleep 2100").is_(
        "late", 0, "it did not end in time", go=BOTH, launches=(1, 1))
    # No clock, no deadline, no result. What has GO is still left to finish, and nothing else is.
    for how in (0, 1):
        t = Try(f"no clock from the start ({how})", trip=f"start 1 blind {how}", usual=False)
        t.limits()
        t.check(t.status == 2 and b"the clock cannot be read" in t.stderr and not t.stdout and not t.out.exists() and t.launches == (0, 0), f"status {t.status}")
        for event, go in (("ready 1", NONE), ("ready 2", NONE), ("go 1", (True, False)), ("go 2", BOTH), ("sync 1", BOTH)):
            Try(f"the clock fails at {event} ({how})", trip=f"{event} blind {how}").is_("rejected", "pair", "the clock cannot be read", go=go, launches=tuple(map(int, go)), killed=NONE)
        t = Try(f"the clock fails, and a worker hangs ({how})", does={1: ["hangs first"]}, trip=f"ready 1 blind {how}")
        t.is_("rejected", "pair", "the clock cannot be read", go=NONE, launches=(0, 0), killed=(False, True))
        t.check(t.wall < 3, "it waited longer than a second")
    Try("the result cannot be written", trip="sync 1 fail 5").is_("rejected", "pair", "the result cannot be written", go=BOTH, launches=(1, 1), killed=NONE)


def stop():
    """SIGTERM, SIGINT and SIGHUP at every moment. Without GO everything is given back, with GO it is left to finish."""
    def after(seconds, number=signal.SIGTERM):
        return lambda t: (time.sleep(seconds), t.process.send_signal(number))
    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        t = Try(f"{number.name} before READY", does={0: ["waits first 0.4"]}, poke=after(0.3, number))
        t.is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
        t = Try(f"{number.name} after GO", does={0: ["waits go 0.8"], 1: ["waits go 0.8"]}, poke=after(0.6, number))
        t.is_("stopped", "pair", "told to stop", go=BOTH, launches=(1, 1), killed=NONE)
    Try("right before the first GO", trip="ask 1 kill 15").is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
    Try("before the first GO", trip="ready 2 kill 15").is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
    Try("between the two", trip="go 1 kill 15").is_("stopped", "pair", "told to stop", go=(True, False), launches=(1, 0), killed=NONE)
    Try("after both", trip="go 2 kill 15").is_("stopped", "pair", "told to stop", go=BOTH, launches=(1, 1), killed=NONE)
    Try("before the result appears", trip="sync 1 kill 15").is_("stopped", "pair", "told to stop", go=BOTH, launches=(1, 1), killed=NONE)
    seen = {}
    for step in range(60):  # from before main to after the end. A result that was there first stays
        t = Try(f"after {step} ms", die=step % 2, poke=after(step / 1000), usual=False)
        how = t.verdict if t.record else "ended by the signal" if t.status == -signal.SIGTERM else f"status {t.status}"
        seen[how] = seen.get(how, 0) + 1
        if t.record:
            t.usual()
            t.check(t.verdict in ("stopped", "committed"), t.verdict)
        else:
            t.limits()
            t.check(t.launches == (0, 0) and t.result is None and t.settled and t.status == -signal.SIGTERM, f"status {t.status}")
    print(f"stop: {seen}", flush=True)


def killed():
    """The coordinator itself is killed. Its workers see the end of their stdin, and no result appears."""
    def kill(*points):
        """As soon as each die is at its point."""
        def poke(t):
            end = time.monotonic() + 3
            while time.monotonic() < end and not all((t.folder / f"times{die}").exists() and any(f" {point}" in what for _, what in t.stamps(die)) for die, point in enumerate(points)):
                time.sleep(0.002)
            t.process.kill()
        return poke
    for point, launches in (("read", (0, 0)), ("go", (1, 1))):
        t = Try(f"killed when both are at {point}", does={d: [f"waits {point} 0.3"] for d in (0, 1)}, poke=kill(point, point), usual=False)
        t.limits()
        t.check(t.settled and t.status == -signal.SIGKILL and t.result is None, "something is left")
        t.check(t.launches == launches and all(one.end and one.end[2:] == (0, 0) for one in t.logs), f"{t.launches} {[one.end for one in t.logs]}")
    t = Try("killed right before the result appears", trip="sync 1 kill 9", usual=False)
    t.limits()
    t.check(t.settled and t.status == -signal.SIGKILL and os.listdir(t.out) == [".part"], f"{os.listdir(t.out)}")
    # Its own memory counts, too.
    t = Try("killed while a worker floods stdout", does={0: ["floods done"], 1: ["waits go 0.01"]}, poke=kill("flooded", "go"), usual=False)
    t.limits()
    t.check(t.settled and t.status == -signal.SIGKILL and t.result is None, "something is left")


def order():
    """The faults are told in the order in which they happened, each with a span of time that holds it."""
    def spans(t):
        for fault in t.faults:
            if fault["what"] in ("it said a", "it said b"):  # and not what the real worker behind it says when it's called off
                times = {what: int(at) for at, what in (line.split(" ", 1) for line in (t.folder / f"times{fault['who'][-1]}").read_text().splitlines())}
                began = next(at for what, at in times.items() if what.startswith("warns"))
                t.check(began <= fault["by"] and fault["after"] <= times["warned"], "outside of its span")
    for one in (0, 1):
        for first in (0, 1):
            t = Try(f"die {one} first, far apart", die=first, does={one: ["warns first a", "waits first 0.4"], 1 - one: ["waits first 0.2", "warns first b", "waits first 0.2"]})
            t.is_("rejected", one, "it said a", go=NONE, launches=(0, 0))
            t.check([f["who"] for f in t.faults] == [f"die {one}", f"die {1 - one}"] and t.record["ordered"], "not both, or not in order")
            spans(t)
            t = Try(f"die {one} first, after GO", die=first, does={one: ["warns go a"], 1 - one: ["waits go 0.3", "leaves go 7"]})
            t.is_("rejected", one, "it said a", go=BOTH)
            t.check([f["what"] for f in t.faults] == ["it said a", "it ended with status 7"] and t.record["ordered"], "not both, or not in order")
            spans(t)
    unsure = 0
    for i in range(12):
        t = Try("both at once", die=i % 2, does={0: ["warns ready a"], 1: ["warns ready b"]})
        t.check(t.verdict == "rejected", t.verdict)
        spans(t)
        unsure += not t.record["ordered"]
    print(f"order: {unsure} of 12 times both at once could not be told apart", flush=True)
    t = Try("both between two looks", does={0: ["waits ready 0.1", "warns ready a"], 1: ["waits ready 0.1", "warns ready b"]}, trip="ready 2 sleep 500")
    t.check(t.verdict == "rejected" and len(t.faults) == 2, "not both")
    spans(t)
    pauses()
    # A signal is no fault of a worker, and what the workers do afterwards comes behind it.
    t = Try("a stop, then a failure", does={1: ["waits go 0.3", "leaves go 4"]}, trip="go 2 kill 15")
    t.is_("stopped", "pair", "told to stop", go=BOTH)
    t.check([f["who"] for f in t.faults] == ["pair", "die 1"], "not both, or not in order")


def pauses():
    """A stop and a fault, both while the coordinator does nothing for a second. Each has its own date, and the earlier one counts."""
    def send(point, after, *numbers):
        def poke(t):
            end = time.monotonic() + t.limit / 1000
            while t.process.poll() is None and time.monotonic() < end:
                if (t.folder / "times0").exists() and any(what == f"waits {point}" for _, what in t.stamps(0)):
                    break
                time.sleep(0.002)
            else:
                state = {p.name: p.read_text()[:512] for p in t.folder.iterdir() if p.name.startswith(("mark", "times"))}
                raise AssertionError(f"{t.name}: missing waits {point} before the stop, status {t.process.poll()}, {state}")
            for number, pause in zip(numbers, after):
                time.sleep(pause)
                if number == signal.SIGTERM:
                    t.sent = now()
                t.process.send_signal(number)
        return poke
    def during(t, first, last):
        return int((t.folder / "mark2").read_text()) <= first < last <= int((t.folder / "mark3").read_text())

    pause = "ready 1 mark 1;ready 2 mark 2;ready 2 sleep 1000;ready 2 mark 3"
    for point, trip, other, go in (("ready", pause, {1: ["mark staged 1"]}, NONE), ("go", "go 2 sleep 1000", {}, BOTH)):
        for act, what in ((f"warns {point} a", "it said a"), (f"leaves {point} 7", "it ended with status 7")) + (((f"says {point} x", "it spoke before GO"),) if point == "ready" else ()):
            for stop_first in (True, False):
                t = Try(f"{act}, and a stop {'before' if stop_first else 'after'} it", does={0: (["mark ready 2"] if point == "ready" else []) + [f"waits {point} 0.6", act], **other}, trip=trip, poke=send(point, [0.4 if stop_first else 0.8], signal.SIGTERM))
                if stop_first:
                    t.is_("stopped", "pair", "told to stop", go=go)
                else:
                    t.is_("rejected", 0, what, go=go)
                acted = next(at for at, done in t.stamps(0) if done.startswith(act.split()[0]) and not done.startswith("waits"))
                found = {fault["what"].split(" before GO")[0]: fault for fault in t.faults}
                for name, at in (("told to stop", t.sent), (what.split(" before GO")[0], acted)):
                    t.check(name in found and at <= found[name]["by"] < at + 0.15 * SECOND and found[name]["after"] <= at + 0.1 * SECOND, f"'{name}' has the wrong date, or none, instead of {at}")
                t.check(t.record["ordered"], "it knows which one was first")
    # Earlier stdout fault beats a later stderr message read in the same look.
    t = Try("says ready x, then warns ready oops, both during a pause",
            does={0: ["mark ready 2", "waits ready 0.2", "says ready x", "waits ready 0.2", "warns ready oops"], 1: ["mark staged 1"]},
            trip=pause)
    t.is_("rejected", 0, "it spoke before GO", go=NONE, launches=(0, 0), killed=NONE)
    acted = next(at for at, done in t.stamps(0) if done == "says ready")
    t.check(t.faults and acted <= t.faults[0]["by"] < acted + 0.15 * SECOND and t.faults[0]["after"] <= acted + 0.1 * SECOND, f"wrong date instead of {acted}")
    warned = next(at for at, event in t.stamps(0) if event == "warned")
    t.check("oops" in t.halves[0]["stderr"] and during(t, acted, warned), "missing warning or outside pause")
    # A pre-existing closed stdin before GO is observed before call-off closes it.
    t = Try("deaf ready, and a stop after it",
            does={0: ["mark ready 2", "waits ready 0.2", "deaf ready", "waits ready 1.0"], 1: ["mark staged 1"]},
            trip=pause, poke=send("ready", [0.7], signal.SIGTERM))
    t.is_("rejected", 0, "it closed its stdin before GO", go=NONE, launches=(0, 0), killed=NONE)
    acted = next(at for at, done in t.stamps(0) if done == "deaf ready")
    found = {fault["what"].split(" before GO")[0]: fault for fault in t.faults}
    for name, at in (("told to stop", t.sent), ("it closed its stdin", acted)):
        t.check(name in found and at <= found[name]["by"] < at + 0.15 * SECOND and found[name]["after"] <= at + 0.1 * SECOND, f"'{name}' has the wrong date, or none, instead of {at}")
    t.check(t.record["ordered"], "it knows which one was first")
    t.check(during(t, acted, t.sent), "closure and signal outside pause")
    # A sustained close can predate a later message or the other pipe closing.
    for second in ("warns ready later", "mute ready"):
        t = Try(f"deaf ready, then {second}, both during a pause",
                does={0: ["mark ready 2", "waits ready 0.2", "deaf ready", "waits ready 0.2", second, "waits ready 0.8"],
                      1: ["mark staged 1"]}, trip=pause)
        t.is_("rejected", 0, "it closed its stdin before GO", go=NONE, launches=(0, 0), killed=NONE)
        acted = next(at for at, done in t.stamps(0) if done == "deaf ready")
        later = next(at for at, event in t.stamps(0) if event in ("muted", "warned"))
        t.check(during(t, acted, later), "pipe faults outside pause")
        t.check(t.faults and acted <= t.faults[0]["by"] < acted + 0.15 * SECOND and t.faults[0]["after"] <= acted + 0.1 * SECOND,
                f"wrong date instead of {acted}")
    # Hold B's first READY read, leaving A's READY and a later byte in the same read.
    first_pause = "ready 1 mark 2;ready 1 sleep 1000;ready 1 mark 3"
    for extra in ([], ["waits ready 0.2", "warns ready later"]):
        t = Try(f"batched READY and byte, stop between them, warning {bool(extra)}",
                does={0: ["mark staged 2", "waits ready 0.5", "says ready x", *extra],
                      1: ["after staged staged"]}, trip=first_pause, poke=send("ready", [0.25], signal.SIGTERM))
        t.is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
        stamps = {what: at for at, what in t.stamps(0)}
        t.check(during(t, stamps["sent READY"], stamps.get("warned", stamps["said"])) and
                stamps["sent READY"] < t.sent < stamps["says ready"], "missing batched schedule")
        if extra:
            t.check("later" in t.halves[0]["stderr"], "missing later warning")
        f = next(f for f in t.faults if f["who"] == "die 0")
        t.check(f["after"] <= stamps["said"] and f["by"] >= stamps["says ready"], "fault excludes offending byte")
        t.check(not t.record["ordered"], "one readiness time cannot date a later byte in the same read")
    # The large input still has bytes unsent when the reader closes during a pause.
    t = Try("half input closed before stop", cut=0,
            does={0: ["mark middle 2", "waits middle 0.2", "deaf middle", "waits middle 1.1", "leaves middle 0"],
                  1: ["after staged mark middle"]}, trip=first_pause, poke=send("middle", [0.65], signal.SIGTERM))
    t.is_("rejected", 0, "it did not take its input", go=NONE, launches=(0, 0), killed=NONE)
    closed = next(at for at, event in t.stamps(0) if event == "deafed")
    t.check(during(t, closed, t.sent), "partial close outside pause")
    # A legal prefix can turn into a malformed line after a stop.
    t = Try("unterminated READY then malformed tail across a stop",
            does={0: ["ready as unended", "mark staged 2", "waits ready 0.5", "says ready x\\n", "waits ready 0.2", "warns ready later"],
                  1: ["after staged staged"]}, trip=first_pause, poke=send("ready", [0.25], signal.SIGTERM))
    t.is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
    events = {what: at for at, what in t.stamps(0)}
    t.check(during(t, events["sent READY"], events["warned"]) and events["sent READY"] < t.sent < events["says ready"] and
            "later" in t.halves[0]["stderr"], "missing malformed suffix schedule")
    t.check(not t.record["ordered"], "a partial line cannot date a later violation")
    # A previously broken reader can have exited by the time it is reaped.
    t = Try("partial close before stop and exit", cut=0,
            does={0: ["mark middle 2", "waits middle 0.2", "deaf middle", "waits middle 0.65", "leaves middle 0"],
                  1: ["after staged mark middle"]}, trip=first_pause, poke=send("middle", [0.65], signal.SIGTERM))
    t.is_("rejected", 0, "it did not take its input", go=NONE, launches=(0, 0), killed=NONE)
    events = {what: at for at, what in t.stamps(0)}
    t.check(during(t, events["deafed"], events["leaves middle"]) and events["deafed"] < t.sent < events["leaves middle"],
            "missing partial input and exit schedule")
    # EOF cannot change the date of an already observed extra result byte.
    t = Try("extra result byte after stop", does={0: ["waits last 0.5", "says last x"]}, poke=send("last", [0.25], signal.SIGTERM))
    t.is_("stopped", "pair", "told to stop", go=BOTH)
    excess = next(at for at, event in t.stamps(0) if event == "says last")
    t.check(t.sent < excess and any(f["what"] == "more than its result" and f["after"] >= t.sent for f in t.faults)
            and t.record["ordered"], "lost the observed order at EOF")
    # A busy pipe can hide its early closure until a later read of EOF.
    t = Try("stdout closes before stop and stdin after",
            does={0: ["mark staged 2", "mute ready", "waits ready 0.6", "deaf ready", "waits ready 0.8"],
                  1: ["after staged staged"]}, trip=first_pause, poke=send("ready", [0.3], signal.SIGTERM))
    t.is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
    events = {what: at for at, what in t.stamps(0)}
    t.check(during(t, events["muted"], events["deafed"]) and events["muted"] < t.sent < events["deafed"], "missing closure schedule")
    t.check(not t.record["ordered"], "a delayed EOF can predate the signal")
    # A first byte that cannot start READY is already a violation, even
    # when the coordinator parses the whole line after the signal.
    for form in ("blank", "bytes"):
        t = Try(f"invalid first byte before stop ({form})",
                does={0: [f"ready as {form}", "mark staged 2", "waits ready 0.5"],
                      1: ["after staged staged"]}, trip=first_pause, poke=send("ready", [0.25], signal.SIGTERM))
        t.is_("rejected", 0, "a malformed READY", go=NONE, launches=(0, 0), killed=NONE)
        sent = next(at for at, event in t.stamps(0) if event == "sent READY")
        t.check(during(t, sent, t.sent), "missing first byte and signal during the pause")
        stop = next(f for f in t.faults if f["what"] == "told to stop")
        t.check(t.record["ordered"] and t.faults[0]["by"] < t.sent and t.faults[0]["by"] <= stop["after"], "lost the first byte date")
    # When the next read begins with the missing newline, the first new
    # byte suffices to prove READY even though the read completes later.
    t = Try("READY completed by a separately observed newline before stop",
            does={0: ["ready as unended", "mark ready 2", "says ready \\n", "waits ready 0.5"],
                  1: ["mark staged 1"]}, trip=pause, poke=send("ready", [0.25], signal.SIGTERM))
    t.is_("stopped", "pair", "told to stop", go=NONE, launches=(0, 0), killed=NONE)
    events = {what: at for at, what in t.stamps(0)}
    stop = next(f for f in t.faults if f["what"] == "told to stop")
    t.check(during(t, events["says ready"], t.sent) and events["said"] < t.sent, "newline outside the pause")
    t.check(events["says ready"] <= t.halves[0]["ready_at"] <= stop["after"], "lost the separate newline date")
    # Exit is an independent reason to reject, regardless of when the coordinator parses stdout.
    for form in ("spaced", "unended"):
        t = Try(f"worker exits before stop with {form} READY",
                does={0: [f"ready as {form}", "mark staged 2", "waits ready 0.2", "leaves ready 0"],
                      1: ["after staged staged"]}, trip=first_pause, poke=send("ready", [0.65], signal.SIGTERM))
        what = "a READY that is cut short" if form == "unended" else "it ended with status 0 before GO"
        t.is_("rejected", 0, what, go=NONE, launches=(0, 0), killed=NONE)
        exit_at = t.halves[0]["exit_at"]
        stop = next(f for f in t.faults if f["what"] == "told to stop")
        leaving = next(at for at, event in t.stamps(0) if event == "leaves ready")
        t.check(during(t, leaving, t.sent) and leaving <= exit_at < stop["after"], "exit was not observed before the stop")
        t.check(t.record["ordered"] and t.faults[0]["by"] <= exit_at, "exit bound was lost")
    # If all of it stands still, nobody has seen anything.
    t = Try("both while the whole process is stopped", does={0: ["waits go 0.5", "warns go a"]}, poke=send("go", [0.1, 0.2, 0.6], signal.SIGSTOP, signal.SIGTERM, signal.SIGCONT))
    t.check(sorted(f["what"] for f in t.faults) == ["it said a", "told to stop"] and not t.record["ordered"], "it claims to know which one was first")


def evidence():
    """Edge cases against this coordinator instead of two.sh."""
    small = INPUTS[8, "reference"]
    longer = WORK / "longer"
    for name, more in (("6A, a forged READY behind the input", ready_line(2, 1, 0).encode() + b"\n"), ("6B, 16 zero bytes behind the input", bytes(16)), ("one more byte", b"x")):
        longer.write_bytes(small.whole + more)
        t = Try(name, args=lambda c: c[:2] + [longer] + c[3:], fault={1: "1 refuse 100"}, usual=False)
        t.check(t.status == 2 and not t.stdout and not t.out.exists() and [one.lines for one in t.logs] == [0, 0], f"status {t.status}")
    for die in (0, 1):
        Try("6C, READY of one die names the other one's address", does={die: [f'ready with {{"bus":{BUS[1 - die]}}}']}).is_(
            "rejected", "pair", "both halves are on the die at", go=NONE, launches=(0, 0), killed=NONE)
        for facts in ('"domain":-1,"bus":-1,"device":-1', '"domain":-1', '"domain":65536', '"bus":999999', '"device":-1', '"input":""', '"input":"not-a-sha256"', f'"input":"{small.digest.upper()}"'):
            Try(f"V2-1, READY with {facts[:40]}", does={die: [f"ready with {{{facts}}}"]}).is_("rejected", die, "a malformed READY", go=NONE, launches=(0, 0), killed=NONE)
    t = Try("6D, die 0 hangs before READY", fault={0: "13 hang 0"}, limit=1500, reserve=900)
    t.is_("late", "pair", "die 0 was not ready in time", go=NONE, launches=(0, 0), killed=(True, False))
    t.check(t.logs[1].end == (24, 0, 0, 0), f"die 1: {t.logs[1].end}")
    t = Try("6E, die 0 hangs after GO", 1, fault={0: "22 hang 0"}, limit=1500, reserve=900)
    t.is_("late", 0, "it did not end in time", go=BOTH, launches=(1, 1), killed=(True, False))
    t.check(t.logs[1].end == (29, 1, 0, 0) and t.halves[1]["exit"] == "status 0", f"die 1: {t.logs[1].end}")
    # 6F is in `killed`, 6G1 and 6G2 in `peers` and `pipes`, 6H in `inputs`.
    for die in (0, 1):
        t = Try("6I, a worker is gone before it has opened anything", 0, does={die: ["leaves first 0"]})
        # Its end of the pipe goes before its exit status comes. What is seen first is a matter of luck.
        t.is_("rejected", die, ("before GO", UNTAKEN), go=NONE, launches=(0, 0), killed=NONE)
        t.check(t.wall < 1, "it waited")
    # Each worker has three pipes of its own and nothing else of this coordinator.
    t = Try("who holds what", does={0: ["shows first"], 1: ["shows first"]})
    t.is_("committed", go=BOTH)
    held = [{line.split()[2]: line.split()[3] for line in (t.folder / f"times{die}").read_text().splitlines() if " has " in line} for die in (0, 1)]
    t.check(all(set(one) == {"0", "1", "2"} and all(end.startswith("pipe:") for end in one.values()) for one in held) and len({*held[0].values(), *held[1].values()}) == 6, f"{held}")
    # The file is read once. What happens to it afterwards is nobody's business.
    path = WORK / "changing"
    path.write_bytes(small.whole)
    t = Try("the input file changes during the run", args=lambda c: c[:2] + [path] + c[3:], does={d: ["waits first 0.3"] for d in (0, 1)},
            poke=lambda t: (time.sleep(0.15), path.write_bytes(bytes(len(small.whole)))))
    t.is_("committed", go=BOTH, launches=(1, 1))
    # A release goes wrong and the next one hangs. The worker tells the first before it tries the second.
    t = Try("one release fails and the next one hangs", fault={1: "26 refuse 999;27 hang 0"}, limit=1500, reserve=900)
    t.is_("rejected", 1, "it said failing", go=BOTH, launches=(1, 1), killed=(False, True))


def arguments():
    """What can't be run isn't started, and nothing that was there is touched."""
    def with_(place, value):
        return lambda command: command[:place] + [value] + command[place + 1:]
    big = WORK / "infinite"
    big.write_bytes(struct.pack("<f", float("inf")) + INPUTS[8, "reference"].whole[4:])
    over = WORK / "overflow"
    over.write_bytes(struct.pack("<f", 3e38) * (2 * 4 * TOTAL[2]))
    link = WORK / "link"
    link.symlink_to(INPUTS[8, "reference"].path)
    bad = {"no such input": with_(2, "/nowhere"), "a directory": with_(2, "/tmp"), "a link": with_(2, link), "the input of another count": with_(2, INPUTS[2, "reference"].path),
           "an infinite number": with_(2, big), "a sum that overflows": lambda c: c[:2] + [over, 2, 3328] + c[5:], "another count": with_(3, 4),
           "another cut": with_(4, 511), "no cut": with_(4, 845), "a third die": with_(5, 2), "a negative die": with_(5, -1), "no limit": with_(6, 0), "too long a limit": with_(6, 600001),
           "no reserve": with_(7, 0), "a reserve as long as the limit": with_(7, 4000), "a word": with_(3, "eight"), "a number with a sign": with_(3, "+8"), "a number with a zero before it": with_(5, "00"), "too few": lambda c: c[:-1], "too many": lambda c: c + ["x"],
           "a directory that can't be made": with_(8, "/nowhere/out")}
    for name, change in bad.items():
        t = Try(name, args=change, usual=False)
        t.check(t.status == 2 and not t.stdout and t.stderr and t.settled and not t.out.exists() and [one.lines for one in t.logs] == [0, 0], f"status {t.status}")

    def old(t):
        t.out.mkdir()
        (t.out / "result").write_bytes(b"old")
    t = Try("a result from before", before=old, usual=False)
    t.check(t.status == 2 and t.result == b"old" and [one.lines for one in t.logs] == [0, 0], f"status {t.status}")
    t = Try("no such worker", worker="/nowhere")
    t.is_("rejected", 0, "its worker cannot be started")


def two_sh():
    """What q8bind's own two.sh does in some of the same cases. Nothing here is a fault of it: it says what it leaves to its caller."""
    global foreign
    foreign = True
    def run(name, cut=2, does=None, seconds=3):
        global attempts
        attempts += 1
        count, first = CUTS[cut]
        folder = WORK / f"{attempts:04}"
        folder.mkdir()
        env = FAKE | {"STAND_IN": json.dumps([{"does": (does or {}).get(d, [])} for d in (0, 1)]), "TRACE": str(folder)}
        process = subprocess.Popen(["/usr/bin/bash", str(LAB / "two.sh"), str(LAB / "stand_in.py"), str(INPUTS[count, "reference"].path), str(count), str(first), str(TOTAL[count] - first),
                                    str(folder / "out")], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            status = process.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            status = "none, it was still waiting"
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        for pid in others():
            os.kill(pid, signal.SIGKILL)
        alone()
        result = folder / "out/result"
        says = "no result" if not result.exists() else "the right result" if result.read_bytes() == INPUTS[count, "reference"].want else "a WRONG result"
        print(f"two.sh: {name}: status {status}, {says}", flush=True)
        return status, says
    check(run("nothing wrong") == (0, "the right result"), "two.sh doesn't work here")
    check(run("the same wrong input for both", does={0: ["flip all"], 1: ["flip all"]}) == (1, "no result"), "expected it to notice")
    check(run("a result flipped and named again", does={1: ["result as rehashed"]}) == (0, "a WRONG result"), "expected a wrong result")
    check(run("a worker hangs after GO", does={1: ["hangs go"]})[0] not in (0, 1), "expected it to wait for ever")


GROUPS = {f.__name__: f for f in (cuts, rounds, identity, inputs, evidence, ready, results, patience, pipes, clock, order, arguments, killed, leftovers, stop, refusals, peers, surprises, hangs, two_sh)}


def main(names):
    global group, log, INPUTS, BEFORE
    if names == ["list"] or set(names) - set(GROUPS):
        print(*GROUPS)
        return 0 if names == ["list"] else 64
    if os.stat("/proc/self/ns/pid").st_ino == 0xEFFFFFFC:
        raise SystemExit("this kills processes it doesn't know, so it has to run in a PID namespace of its own")
    WORK.mkdir()
    BEFORE = processes()
    if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0):  # what a killed coordinator leaves is handed to this process
        raise SystemExit("prctl")
    log = (WORK / "records.jsonl").open("w")
    INPUTS = {(count, kind): Input(count, kind) for count in TOTAL for kind in ("reference", "hard")}
    for name in sorted(names or GROUPS, key="two_sh".__eq__):  # last, wherever it was named
        group, began, before = name, time.monotonic(), attempts
        GROUPS[name]()
        passed, total = tally.get(name, (0, 0))
        print(f"{name}: {passed}/{total} checks, {attempts - before} attempts, {time.monotonic() - began:.1f} s, largest process so far {largest()} MiB", flush=True)
    log.close()
    passed, total = (sum(x) for x in zip(*tally.values()))
    print(f"{passed}/{total} checks in {attempts} attempts. The largest process here had {largest()} MiB. "
          "All of it simulated: the driver is q8bind's fake, and no kernel ran")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
