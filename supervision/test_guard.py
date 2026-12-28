#!/usr/bin/env python3
"""Targeted controls of guard.py against harmless workers. check.sh runs them in an offline sandbox.

GUARD=FILE tests another guard. Rows come from synthetic.py, never from a sensor. Times are upper
bounds: they end when this process saw that the worker and its helper were gone.
"""
import fcntl
import importlib.util
import json
import os
import select
import signal
import subprocess
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from signal import SIGCONT, SIGKILL, SIGSTOP, SIGTERM, SIGUSR1

HERE = Path(__file__).resolve().parent
# The time namespace takes effect only for grandchildren of this test
# runner. Its two waiting ancestors are observers, never worker processes.
RUNNER = os.getpid()
GUARD = Path(os.environ.get("GUARD", HERE / "guard.py"))
sys.path.insert(0, str(HERE))
import caller  # its limits are the ones that count

FINE, HOT = "[NOW,40,45,41,43]", "[NOW,97,45,41,43]"
MS = 10**6
MARGIN = 250  # ms for this machine, on top of what the guard is allowed
GRACE = 0.1
# Both ignore SIGTERM and end by themselves after 8 s
STUBBORN = ["/usr/bin/bash", "-c", "trap '' TERM; sleep 8 & echo ready; exec sleep 8"]


def now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def processes():
    """PID, parent and state of everything in this PID namespace except its init, this test and its parent."""
    found = {}
    for name in os.listdir("/proc"):
        if name.isdigit() and int(name) not in (1, RUNNER, os.getpid(), os.getppid()):
            try:
                state, parent = Path(f"/proc/{name}/stat").read_text().rpartition(")")[2].split()[:2]
                found[int(name)] = (int(parent), state)
            except (FileNotFoundError, ProcessLookupError):
                pass
    return found


def setUpModule():
    if processes():
        raise SystemExit("run check.sh: these controls need a PID namespace of their own")


def lines(data):
    return [json.loads(line) for line in data.splitlines()]


class Session:
    """One guard with its worker and, with steps, a synthetic stream. Everything is gone afterwards."""

    def __init__(self, command, limit=5, grace=GRACE, steps=None, split=None, flags="-IBS", events=None, options=()):
        split = steps is not None if split is None else split
        self.source, given, args = None, [], []
        if split:
            self.events, theirs = events or os.pipe()
            given, args = [theirs], ["--events-fd", str(theirs)]
        if steps is not None:
            rows, write = os.pipe()
            self.source = subprocess.Popen([sys.executable, "-IBS", HERE / "synthetic.py", *steps], stdin=subprocess.DEVNULL, stdout=write)
            os.close(write)
            if steps and steps[0] != "silent":
                select.select([rows], [], [], 5)  # the guard gives up on a stream that starts too late
            given, args = [*given, rows], [*args, "--telemetry-fd", str(rows)]
        self.guard = subprocess.Popen([sys.executable, flags, GUARD, *args, *options, str(limit), str(grace), *command],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=given)
        for fd in given:
            os.close(fd)
        if not split:
            self.events = self.guard.stderr.fileno()
        self.text, self.status = b"", None

    def ready(self):
        """Wait for the worker. An earlier end is a failure and not a hang."""
        line = self.guard.stdout.readline()
        if line != b"ready\n":
            raise AssertionError(f"no worker: {line!r}, guard {self.guard.wait(5)}, {self.guard.stderr.read()[:200]!r}")

    def send(self, number, target=None):
        """Signal the guard, its keeper or the source, and return the moment before that."""
        at = now()
        os.kill(target or self.guard.pid, number)
        return at

    def keeper(self):
        return next(pid for pid, (parent, _) in processes().items() if parent == self.guard.pid)

    def alive(self):
        """Every process that still runs, except the guard and the source."""
        mine = {self.guard.pid, self.source.pid if self.source else None}
        return {pid for pid, (_, state) in processes().items() if pid not in mine and state != "Z"}

    def gone(self, patience=2.0):
        """The moment when nothing of the worker ran any more. None if that takes longer than patience in seconds."""
        end = now() + patience * 1e9
        while self.alive():
            if now() > end:
                return None
            time.sleep(0.002)
        return now()

    def finish(self):
        """The guard's exit status. Its events are in self.said, the worker's raw stderr is in self.stderr."""
        self.status = self.guard.wait(5)
        self.stdout, self.stderr = self.guard.stdout.read(), self.guard.stderr.read()
        self.text = self.stderr
        if self.events != self.guard.stderr.fileno():
            with open(self.events, "rb", closefd=False) as file:
                self.text = file.read()
        return self.status

    @property
    def said(self):
        return {event["event"]: event for event in reversed(lines(self.text))}

    @property
    def stops(self):
        """Why it was stopped: a reason, or the row at a limit. Guard and keeper may both have one."""
        return [event.get("reason", event.get("reading")) for event in lines(self.text) if event["event"] == "stopping"]

    @property
    def rows(self):
        return [event["row"] for event in lines(self.text) if event["event"] == "sample"]

    def close(self):
        for process in (self.guard, self.source):
            if process:
                process.kill()  # does nothing to one that was reaped
                process.wait(5)
        if self.events != self.guard.stderr.fileno():
            os.close(self.events)
        self.guard.stdout.close()
        self.guard.stderr.close()
        if self.gone() is None:
            raise SystemExit("could not empty the sandbox")


@contextmanager
def session(*args, **options):
    this = Session(*args, **options)
    try:
        yield this
    finally:
        this.close()


def full_pipe():
    """A pipe that takes nothing more, as if its reader had stopped reading."""
    read, write = os.pipe()
    os.set_blocking(write, False)
    try:
        while True:
            os.write(write, b"\n" * 4096)
    except BlockingIOError:
        os.set_blocking(write, True)
    return read, write


def row(at, *values):
    return json.dumps([at, *(values or (40, 45, 41, 43))]).encode() + b"\n"


def supervised(command, change=lambda guard: None, until="launched", last=lambda: row(now(), 97, 45, 41, 43), limit=2, grace=GRACE):
    """main() of the guard in a child of this test, after change(guard) has slowed a part of it, so that a race always ends the same way.

    It gets a good row every 20 ms. After the event `until` it gets `last` in one write, or the end of the stream if that is empty.
    Returns its exit status, its events and what the worker wrote."""
    (rows, feed), (events, theirs), (out, written) = pipes = [os.pipe() for _ in range(3)]
    pid = os.fork()
    if pid == 0:
        try:
            for fd in (feed, events, out):
                os.close(fd)
            os.dup2(written, 1)
            os.dup2(os.open("/dev/null", os.O_WRONLY), 2)
            os.close(written)
            guard = load()
            change(guard)
            os._exit(guard.main(limit, grace, command, theirs, rows))
        finally:
            os._exit(99)
    for fd in (rows, theirs, written):
        os.close(fd)
    said, wanted = b"", f'"{until}"'.encode()
    try:
        while True:
            while select.select([events], [], [], 0)[0]:
                more = os.read(events, 1 << 16)
                if not more:
                    raise AssertionError(f"never said {until}: {said!r}")
                said += more
            if wanted in said:
                break
            os.write(feed, row(now()))
            time.sleep(0.02)
        if data := last():
            os.write(feed, data)
        else:
            os.close(feed)
            feed = None
        while more := os.read(events, 1 << 16):
            said += more
        with open(out, "rb", closefd=False) as file:
            return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), lines(said), file.read()
    finally:
        for fd in (feed, events, out):
            if fd is not None:
                os.close(fd)


def told(events, *names):
    """What a caller reads of these events. None if it refuses them."""
    return caller.told([event for event in events if event["event"] != "sample"], "armed", "launched", *names)


TRIP, RUN = ("stopping", "stopped", "released"), ("stopped", "released")


class Control(unittest.TestCase):
    def soon(self, since, s, allowed):
        """Everything of the worker is gone at most `allowed` ms after `since`. Returns when that was."""
        gone = s.gone()
        self.assertIsNotNone(gone, "the worker still runs")
        self.took = (gone - since) / MS
        self.assertLessEqual(self.took, allowed)
        return gone


class Sup01_Blocked(Control):
    """A reader that has stopped reading holds up no stop."""

    def test_full_shared_stderr(self):
        noisy = ["/usr/bin/bash", "-c", "trap '' TERM; echo ready; (head -c 99999 /dev/zero >&2) & exec sleep 8"]
        with session(noisy, limit=0.3) as s:
            s.ready()
            began = now()
            self.soon(began, s, 300 + 100 + MARGIN)
            self.assertEqual(s.guard.wait(5), 2)

    def test_full_events_and_a_trip(self):
        with session(STUBBORN, steps=[FINE, "[NOW,97,45,41,43]"], events=full_pipe()) as s:
            s.ready()
            hot = s.send(SIGUSR1, s.source.pid)
            self.soon(hot, s, 100 + MARGIN)
            self.assertEqual(s.guard.wait(5), 2)

    def test_lost_events_are_no_success(self):
        with session(["/usr/bin/echo", "ran"], steps=[FINE], events=full_pipe()) as s:
            self.assertEqual((s.guard.wait(5), s.guard.stdout.read()), (1, b"ran\n"))

    def test_only_the_last_event_is_lost(self):
        """The keeper wrote everything it had to say. Only the guard knows that its own last word is missing."""
        with session(["/usr/bin/echo", "ran"], split=True) as s:
            self.assertEqual(s.finish(), 0)
            whole, last = len(s.text), len(s.text.splitlines(True)[-1])
        read, write = os.pipe()
        self.assertEqual(fcntl.fcntl(write, fcntl.F_SETPIPE_SZ, 4096), 4096)
        os.write(write, b"\n" * (4096 - whole + last // 2))  # room for all but a half of it
        with session(["/usr/bin/echo", "ran"], split=True, events=(read, write)) as s:
            self.assertEqual(s.guard.wait(5), 1)
            self.assertEqual([event["event"] for event in lines(os.read(read, 4096).lstrip(b"\n"))], ["armed", "started", "launched", "stopped"])


class Sup02_Telemetry(Control):
    """The limits of a caller stop a worker, and so does the loss of the stream."""

    def trip(self, step, reason, allowed):
        with session(STUBBORN, steps=[FINE, step]) as s:
            s.ready()
            at = s.send(SIGUSR1, s.source.pid)
            gone = self.soon(at, s, allowed)
            self.assertEqual(s.finish(), 2, step)
            if reason:
                self.assertIn(reason, s.stops, step)
            times = [s.said[name]["t"] for name in ("armed", "launched", "stopping", "stopped", "released")]
            self.assertEqual(times, sorted(times))
            return s, gone

    def test_every_stop(self):
        for values in ("97,45,41,43", "40,111,41,43", "96.5,110.5,41,43", "40,45,70,43", "40,45,41,70"):
            with self.subTest(values):
                s, gone = self.trip(f"[NOW,{values}]", None, 100 + MARGIN)
                [row] = s.stops
                self.assertTrue(caller.reading(row) and caller.at_stop(row))
                self.assertEqual(row[1:], json.loads(f"[{values}]"))
                self.assertTrue(s.said["armed"]["t"] < row[0] <= s.said["stopping"]["t"])
                self.assertLessEqual(gone - row[0], caller.MAX_STOP)

    def test_events_have_the_fields_that_a_caller_reads(self):
        """A caller refuses an event with any other field. Only the samples go elsewhere."""
        fields = {"armed": {"limit", "grace"}, "started": set(), "launched": {"command"}, "stopping": {"reading"},
                  "stopped": {"exit", "forced", "left"}, "released": set()}
        for step, names, status in ((HOT, list(fields), -15), (None, [name for name in fields if name != "stopping"], 0)):
            command = ["/usr/bin/bash", "-c", "echo ready; exec sleep 8" if step else "echo ready"]
            with session(command, steps=[FINE, *filter(None, [step])]) as s:
                s.ready()
                if step:
                    s.send(SIGUSR1, s.source.pid)
                s.finish()
                events = [event for event in lines(s.text) if event["event"] != "sample"]
                self.assertEqual({event["event"]: event.keys() - {"event", "t"} for event in events}, {name: fields[name] for name in names})
                self.assertEqual(len(events), len(names))
                self.assertTrue(all(type(event["t"]) is int for event in events) and type(s.said["armed"]["grace"]) is float)
                self.assertEqual([s.said["stopped"][name] for name in ("exit", "forced", "left")], [status, False, False])

    def test_a_stop_is_timed_before_the_keeper_hears_of_it(self):
        """The worker is long gone when the guard gets to its events. A caller refuses a stop that comes after the end."""
        def slow(guard):
            extend = guard.extend

            def late(lease, deadline):
                extend(lease, deadline)
                if not deadline:
                    time.sleep(0.05)
            guard.extend = late

        def burst():
            at = now()
            return b"".join(row(at - i * 1000) for i in range(8, 0, -1)) + row(at, 97, 45, 41, 43)

        status, events, _ = supervised(["/usr/bin/sleep", "8"], slow, last=burst)
        said = told(events, *TRIP)
        self.assertTrue(status == 2 and said, events)
        self.assertEqual((said["stopping"]["reading"][1], said["stopped"]["exit"]), (97, -15))
        samples = [event for event in events if event["event"] == "sample"]
        self.assertTrue(all(event["row"][0] <= event["t"] <= said["stopping"]["t"] for event in samples), events)
        self.assertTrue(all(0 < b["row"][0] - a["row"][0] for a, b in zip(samples, samples[1:])))  # none is there twice
        self.assertEqual(said["stopping"]["reading"][0] - samples[-8]["row"][0], 8000)  # and none is missing

    def test_a_worker_that_was_faster_than_the_stop(self):
        """It ended by itself after the guard's decision. That is no trip, and a caller must not take it for one."""
        def sees_the_end_first(guard):
            say = guard.say

            def late(event, *args, **facts):
                at = say(event, *args, **facts)
                if event == "launched":
                    time.sleep(0.3)
                return at
            guard.say = late

        def sees_the_stop_first(guard):
            newest = guard.newest

            def late(*args):
                if (deadline := newest(*args)) == 0:
                    time.sleep(0.3)  # the guard kills it after 0.45
                return deadline
            guard.newest = late

        for change in (sees_the_end_first, sees_the_stop_first):
            with self.subTest(change.__name__):
                status, events, _ = supervised(["/usr/bin/sleep", "0.15"], change, grace=0.2)
                self.assertEqual((status, told(events, *TRIP), told(events, *RUN)), (2, None, None), events)
                said = {event["event"]: event for event in events}
                self.assertEqual((said["stopping"]["reading"][1], said["stopped"]["exit"], said["error"]["text"]),
                                 (97, 0, "the keeper ended without stopping the worker"))

    def test_a_lost_reason_is_known(self):
        """The keeper stopped the worker for its own reason and could not say so. The record then looks like a trip, unless the loss shows."""
        def change(guard):
            say = guard.say

            def late(event, *args, **facts):
                sink = guard.sink
                if facts.get("reason") == "lease":
                    guard.sink = lambda line: 0  # as a full pipe
                at = say(event, *args, **facts)
                guard.sink = sink
                if event == "launched":
                    time.sleep(0.6)  # until the lease is over
                return at
            guard.say = late

        status, events, _ = supervised(["/usr/bin/sleep", "8"], change, last=lambda: time.sleep(0.35) or row(now(), 97, 45, 41, 43), grace=0.2)
        said = {event["event"]: event for event in events}
        self.assertEqual((status, said["stopping"]["reading"][1], told(events, *TRIP)), (2, 97, None), events)
        self.assertEqual(said["error"]["text"], "events were lost")

    def test_loss_after_a_clean_end(self):
        """The worker has succeeded and its output is out, but no good row covers its end. Only the guard's exit status says so in time."""
        for name, last in (("trip", lambda: row(now(), 97, 45, 41, 43)), ("ended", lambda: b""), ("gap", lambda: b"[")):
            with self.subTest(name):
                status, events, out = supervised(["/usr/bin/echo", "ran"], until="stopped", last=last)
                self.assertEqual((status, out), (2, b"ran\n"))
                self.assertEqual([event["event"] for event in events if event["event"] not in ("sample", "error")],  # an error if the keeper was still ending
                                 ["armed", "started", "launched", "stopped", "stopping", "released"])
                self.assertEqual((told(events, *TRIP), told(events, *RUN)), (None, None))

    def test_silence(self):
        s, gone = self.trip("silent", "gap", 500 + 100 + MARGIN)
        self.assertLessEqual(gone - s.rows[-1][0], (500 + 100 + MARGIN) * MS)

    def test_end_of_stream(self):
        with session(STUBBORN, steps=[FINE]) as s:
            s.ready()
            self.soon(s.send(SIGUSR1, s.source.pid), s, 100 + MARGIN)
            self.assertEqual((s.finish(), s.stops), (2, ["ended"]))
            self.assertEqual(len(s.rows), len({row[0] for row in s.rows}))  # the stop repeats none of them

    def test_source_killed(self):
        with session(STUBBORN, steps=[FINE]) as s:
            s.ready()
            self.soon(s.send(SIGKILL, s.source.pid), s, 100 + MARGIN)
            self.assertEqual((s.finish(), s.stops), (2, ["ended"]))

    def test_source_frozen(self):
        with session(STUBBORN, steps=[FINE]) as s:
            s.ready()
            self.soon(s.send(SIGSTOP, s.source.pid), s, 500 + 100 + MARGIN)
            self.assertEqual(s.finish(), 2)
            self.assertIn("gap", s.stops)

    def test_garbage(self):
        for step in ("Trouble", "[NOW,NaN,45,41,43]", "x" * 300):
            with self.subTest(step[:20]):
                self.trip(step, "malformed", 100 + MARGIN)

    def test_no_launch_without_a_good_row(self):
        for steps, reason in ((["silent"], "gap"), ([], "ended"), (["[NOW,40,111,41,43]"], None), (["[1,40,45,41,43]"], "clock")):
            with self.subTest(steps):
                with session(["/usr/bin/echo", "ran"], steps=steps) as s:
                    self.assertEqual((s.finish(), s.stdout), (2, b""))
                    self.assertEqual((s.said["stopping"].get("reason"), "launched" in s.said), (reason, False))

    def test_harmless_run(self):
        """Just below every limit nothing trips, and the rows cover the run as a caller wants it."""
        with session(["/usr/bin/sleep", "0.8"], steps=["[NOW,96.9,110,69.9,69.9]"]) as s:
            self.assertEqual(s.finish(), 0, s.text)
            said, times = s.said, [row[0] for row in s.rows]
            self.assertTrue(all(map(caller.reading, s.rows)) and not any(map(caller.at_stop, s.rows)))
            self.assertTrue(said["armed"]["t"] <= times[0] <= said["launched"]["t"])
            self.assertTrue(said["stopped"]["t"] <= times[-1] <= said["released"]["t"])
            self.assertTrue(all(0 < b - a <= caller.MAX_GAP for a, b in zip(times, times[1:])))
            self.assertNotIn("stopping", said)

    def test_same_judgement_as_the_caller(self):
        guard = load()
        self.assertEqual((guard.GAP, list(guard.STOPS), guard.STOP_BOTH), (caller.MAX_GAP, caller.STOPS, caller.STOP_BOTH))
        odd = [0, 0.99, 1, -1, 40, 69.9, 70, 96, 96.9, 97, 110, 110.1, 111, 999.9, 1000, float("nan"), float("inf"), True, None, "40", [40], 10**30]
        count = 0
        for a in odd:
            for b in odd:
                for row in ([1000, a, b, 40, 40], [1000, 40, 40, a, b]):
                    count += 1
                    stop = not caller.reading(row) or caller.at_stop(row)
                    self.assertEqual(guard.unsafe(row, 0, 1000, 1001) is not None, stop, row)
        for row in (None, 5, {}, [], [1000, 40, 45, 41], [1000, 40, 45, 41, 43, 1], [1000.0, 40, 45, 41, 43], [True, 40, 45, 41, 43], ["1000", 40, 45, 41, 43]):
            self.assertFalse(caller.reading(row))
            self.assertEqual(guard.unsafe(row, 0, 1000, 1001), "malformed", row)
        self.assertEqual(count, 2 * len(odd) ** 2)

    def test_order_and_age_of_rows(self):
        guard, gap = load(), caller.MAX_GAP
        self.assertLess(guard.GAP + guard.MAX_GRACE * 1e9 + guard.SLACK, caller.MAX_STOP)  # an old row and a frozen keeper
        for name, time_, before, armed, at, reason in (
                ("first", 1000, 0, 1000, 1000, None), ("next", 2000, 1000, 1000, 2000, None),
                ("largest gap", 1000 + gap, 1000, 1000, 1000 + gap, None), ("over it", 1001 + gap, 1000, 1000, 1001 + gap, "gap"),
                ("oldest", 1000, 900, 900, 1000 + gap, None), ("too old", 1000, 900, 900, 1001 + gap, "gap"),
                ("same time", 1000, 1000, 1000, 2000, "clock"), ("backwards", 999, 1000, 900, 2000, "clock"),
                ("future", 2001, 1000, 1000, 2000, "clock"), ("from before the guard", 1000, 0, 5 * gap, 5 * gap, None)):
            self.assertEqual(guard.unsafe([time_, 40, 45, 41, 43], before, armed, at), reason, name)


class Sup03_Clock(Control):
    """Times and timers use the clock that counts while the machine sleeps."""

    def test_time_namespace(self):
        """600 s of earlier sleep, as CLOCK_BOOTTIME shows it and CLOCK_MONOTONIC does not."""
        out, tell = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                user, group = os.getuid(), os.getgid()
                os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWTIME)
                for name, text in (("setgroups", "deny"), ("uid_map", f"{user} {user} 1"), ("gid_map", f"{group} {group} 1"),
                                   ("timens_offsets", "boottime 600 0")):
                    Path(f"/proc/self/{name}").write_text(text)
                if os.fork() == 0:  # the first child is in the new namespace
                    slow = time.monotonic_ns()
                    facts = {"start": now(), "ahead": now() - slow}
                    for mode, options in (("time", {}), ("telemetry", {"steps": [FINE]})):
                        with session(["/usr/bin/sleep", "0.3"], **options) as s:
                            facts[mode] = {"exit": s.finish(), "t": [event["t"] for event in lines(s.text)] if s.status == 0 else []}
                    os.write(tell, json.dumps(facts | {"end": now()}).encode())
                else:
                    _, status = os.wait()
                    if status:
                        raise RuntimeError(f"clock test child status {status}")
            except BaseException as exc:
                os.write(tell, json.dumps({"error": repr(exc)}).encode())
            finally:
                os._exit(0)
        os.close(tell)
        with open(out, "rb") as file:
            facts = json.loads(file.read() or b"{}")
        os.waitpid(pid, 0)
        self.assertIn("ahead", facts, f"failed to observe the time namespace: {facts}")
        self.assertGreaterEqual(facts["ahead"], 600 * 10**9)
        for mode in ("time", "telemetry"):
            self.assertEqual(facts[mode]["exit"], 0, mode)
            self.assertTrue(facts[mode]["t"] and all(facts["start"] <= t <= facts["end"] for t in facts[mode]["t"]), mode)

    def test_kernel_timers(self):
        """What the kernel says about the timers of a running guard and keeper: CLOCK_BOOTTIME is 7, TFD_TIMER_ABSTIME is 1."""
        with session(STUBBORN) as s:
            s.ready()
            for pid in (s.guard.pid, s.keeper()):
                clocks = [text for text in (Path(file).read_text() for file in Path(f"/proc/{pid}/fdinfo").iterdir()) if "clockid" in text]
                self.assertTrue(clocks)
                for text in clocks:
                    self.assertIn("clockid: 7\n", text)
                    self.assertIn("settime flags: 01\n", text)

    def test_expired_lease_cannot_be_renewed(self):
        """What a keeper finds after the machine slept: its deadline has passed and newer leases wait in the pipe."""
        with session(STUBBORN, steps=[FINE]) as s:
            s.ready()
            keeper = s.keeper()
            s.send(SIGSTOP, keeper)
            time.sleep(0.7)  # the guard goes on and grants about seven more
            woken = s.send(SIGCONT, keeper)
            self.soon(woken, s, 100 + MARGIN)
            self.assertEqual(s.finish(), 2)
            self.assertIn("lease", s.stops)


class Sup04_Guard(Control):
    """The worker does not outlive the supervision, whether the guard dies or hangs."""

    def test_frozen_without_telemetry(self):
        with session(STUBBORN) as s:
            s.ready()
            self.soon(s.send(SIGSTOP), s, 500 + 100 + MARGIN)
            s.send(SIGCONT)
            self.assertEqual(s.finish(), 2)

    def test_frozen_with_telemetry(self):
        with session(STUBBORN, steps=[FINE]) as s:
            s.ready()
            self.soon(s.send(SIGSTOP), s, 500 + 100 + MARGIN)
            s.send(SIGCONT)
            self.assertEqual(s.finish(), 2)
            self.assertIn("lease", s.stops)

    def test_killed_with_telemetry(self):
        with session(STUBBORN, steps=[FINE], grace=0.2) as s:
            s.ready()
            self.assertGreaterEqual(len(s.alive()), 3)  # the keeper, the worker and its helper
            self.soon(s.send(SIGKILL), s, caller.MAX_GAP / MS)
            self.assertEqual(s.finish(), -9)


    def test_starved_keeper_and_a_trip(self):
        """The keeper woke up after its lease, so the row did not stop the worker in time. Both say why, and a caller refuses two reasons."""
        with session(["/usr/bin/bash", "-c", "echo ready; exec sleep 8"], steps=[FINE, HOT], grace=0.2) as s:
            s.ready()
            s.send(SIGSTOP, s.keeper())
            time.sleep(0.45)
            hot = s.send(SIGUSR1, s.source.pid)
            time.sleep(0.15)
            s.send(SIGCONT, s.keeper())
            self.soon(hot, s, caller.MAX_STOP / MS)
            self.assertEqual((s.finish(), len(s.stops), "lease" in s.stops, "killing" in s.said), (2, 2, True, False), s.text)
            self.assertIsNone(told(lines(s.text), *TRIP))

    def test_worker_in_a_sandbox_of_its_own(self):
        """A worker that is a sandbox itself: bwrap with another PID namespace and session inside this one."""
        inner = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib",
                 "/lib64", "--proc", "/proc", "--dev", "/dev", *STUBBORN]
        for number, target, status in ((SIGKILL, "guard", -9), (SIGUSR1, "source", 2)):
            with session(inner, steps=[FINE, "[NOW,40,111,41,43]"]) as s:
                s.ready()
                self.assertGreaterEqual(len(s.alive()), 4)
                self.soon(s.send(number, getattr(s, target).pid), s, 100 + MARGIN)
                self.assertEqual(s.finish(), status)

    def test_killed_while_the_keeper_is_frozen(self):
        """Only the kernel can end this one."""
        with session(STUBBORN, steps=[FINE], grace=0.2) as s:
            s.ready()
            s.send(SIGSTOP, s.keeper())
            self.soon(s.send(SIGKILL), s, caller.MAX_GAP / MS)

    def test_signal_that_only_the_keeper_got(self):
        """Just after the fork it still shares the pipe that wakes the guard. The guard must stop and not spin."""
        guard = load()
        started = os.times()
        pid = os.fork()
        if pid == 0:
            try:
                null = os.open("/dev/null", os.O_WRONLY)
                os.dup2(null, 1)
                os.dup2(null, 2)
                keep = guard.keep
                guard.keep = lambda *args: (os.kill(os.getpid(), SIGTERM), keep(*args))[1]
                os._exit(guard.main(2, 0.1, STUBBORN))
            finally:
                os._exit(99)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 2)
        ended = os.times()
        self.assertLess(ended.children_user + ended.children_system - started.children_user - started.children_system, 0.5)


class Sup05_Events(Control):
    """A worker cannot write among the events, and its stderr stays as it wrote it."""
    FORGE = "for i in $(seq 0 40); do (echo '{\"event\": \"armed\", \"t\": 1}' >&$i) 2>/dev/null; done; printf 'Trouble { x }\\nhalf' >&2"

    def test_split(self):
        with session(["/usr/bin/bash", "-c", self.FORGE], split=True) as s:
            self.assertEqual(s.finish(), 0)
            self.assertEqual([event["event"] for event in lines(s.text)], ["armed", "started", "launched", "stopped", "released"])
            self.assertGreater(s.said["armed"]["t"], 1)
            self.assertTrue(s.stderr.endswith(b"Trouble { x }\nhalf"))
            self.assertNotIn(b"launched", s.stderr)

    def test_events_in_a_file(self):
        file = os.memfd_create("events")  # a regular file, though the sandbox has no writable folder
        with session(["/usr/bin/echo", "ran"], steps=[FINE], events=(file, os.dup(file))) as s:
            self.assertEqual((s.guard.wait(5), s.guard.stdout.read()), (0, b"ran\n"))
            said = [event["event"] for event in lines(os.pread(file, 1 << 16, 0))]
            self.assertEqual([name for name in said if name != "sample"], ["armed", "started", "launched", "stopped", "released"])
            self.assertGreaterEqual(said.count("sample"), 2)

    def test_telemetry_needs_its_own_events(self):
        rows, write = os.pipe()
        for events in ([], ["--events-fd", "2"], ["--events-fd", "1"]):
            done = subprocess.run([sys.executable, "-IBS", GUARD, *events, "--telemetry-fd", str(rows), "2", "0.1", "/usr/bin/echo", "ran"],
                                  stdin=subprocess.DEVNULL, capture_output=True, pass_fds=[rows], timeout=5)
            self.assertEqual((done.returncode, done.stdout), (64, b""), events)
        os.close(rows)
        os.close(write)

    def test_files_that_cannot_work(self):
        """Events that nobody can read, or rows that nobody can send, show before anything starts."""
        (rows, feed), (events, theirs), (dead, unread) = [os.pipe() for _ in range(3)]
        os.close(dead)
        readonly = os.open(HERE / "README.md", os.O_RDONLY)
        for name, args in {
            "events only for reading": ["--events-fd", events], "events in a read-only file": ["--events-fd", readonly],
            "events without a reader": ["--events-fd", unread], "rows only for writing": ["--events-fd", theirs, "--telemetry-fd", feed],
            "both ends of one pipe": ["--events-fd", feed, "--telemetry-fd", rows], "one for both": ["--events-fd", theirs, "--telemetry-fd", theirs],
            "two for events": ["--events-fd", unread, "--events-fd", theirs], "two for rows": ["--events-fd", theirs, "--telemetry-fd", feed, "--telemetry-fd", rows],
            "closed": ["--events-fd", 99], "no number": ["--events-fd", "x"], "negative": ["--events-fd", -1],
        }.items():
            with self.subTest(name):
                done = subprocess.run([sys.executable, "-IBS", GUARD, *map(str, args), "2", "0.1", "/usr/bin/echo", "ran"], stdin=subprocess.DEVNULL,
                                      capture_output=True, pass_fds=[rows, feed, events, theirs, unread, readonly], timeout=5)
                said = os.read(events, 1 << 16) if select.select([events], [], [], 0)[0] else b""
                self.assertEqual((done.returncode, done.stdout, said), (64, b"", b""))
        for fd in (rows, feed, events, theirs, unread, readonly):
            os.close(fd)

    def test_stderr_named_as_the_file_for_events(self):
        """Left out, --events-fd means stderr. Given, it takes a file that the worker does not have, and 2 never is one, whatever it is open for."""
        def run(stderr, *args):
            read, write = os.pipe()
            files = {"pipe": write, "closed": write, "read-only": os.open(GUARD, os.O_RDONLY), "full": os.open("/dev/full", os.O_WRONLY)}
            done = subprocess.run([sys.executable, "-IBS", GUARD, *args, "/usr/bin/echo", "ran"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=files[stderr], preexec_fn=(lambda: os.close(2)) if stderr == "closed" else None, timeout=5)
            for fd in {*files.values()}:
                os.close(fd)
            with open(read, "rb") as file:
                return done.returncode, done.stdout, file.read()

        for stderr in ("pipe", "read-only", "full", "closed"):
            for args in (["--events-fd", "2", "2", "0.1"], ["--events-fd", "02", "2", "0.1"], ["0", "0.1"]):  # the last has only a bad LIMIT
                with self.subTest(stderr=stderr, args=args):
                    status, out, text = run(stderr, *args)
                    self.assertEqual((status, out, b'"event"' in text, b"guard.py [--events-fd N]" in text), (64, b"", False, stderr == "pipe"))
        status, out, text = run("pipe", "2", "0.1")
        self.assertEqual((status, out, [event["event"] for event in lines(text)]), (0, b"ran\n", ["armed", "started", "launched", "stopped", "released"]))

    def test_same_file_under_another_number(self):
        out, write = os.pipe()
        done = subprocess.run([sys.executable, "-IBS", GUARD, "--events-fd", str(write), "2", "0.1", "/usr/bin/true"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=write, pass_fds=[write], timeout=5)
        os.close(out)
        os.close(write)
        self.assertEqual(done.returncode, 64)


class Sup06_Spoof(Control):
    def test_worker_signals_its_keeper(self):
        """The worker fails by itself and must not look like one that was stopped."""
        with session(["/usr/bin/bash", "-c", "for s in TERM INT HUP USR1 CHLD ALRM KILL; do kill -$s 1; done; sleep 0.2; exit 7"]) as s:
            self.assertEqual(s.finish(), 1, s.text)


class Others(Control):
    """Findings that share a line with the ones above."""

    def test_sup07_frozen_keeper_told(self):
        with session(STUBBORN, grace=0.2) as s:
            s.ready()
            s.send(SIGSTOP, s.keeper())
            self.soon(s.send(SIGTERM), s, 200 + 250 + MARGIN)
            self.assertEqual(s.guard.wait(5), 2)

    def test_sup07_frozen_keeper_trip(self):
        with session(STUBBORN, grace=0.2, steps=[FINE, "[NOW,40,45,70,43]"]) as s:
            s.ready()
            s.send(SIGSTOP, s.keeper())
            gone = self.soon(s.send(SIGUSR1, s.source.pid), s, 100 + 200 + 250 + MARGIN)
            self.assertEqual((s.finish(), "killing" in s.said, "error" in s.said), (2, True, False))
            self.assertLessEqual(gone - s.stops[0][0], caller.MAX_STOP)

    def test_sup08_told_before_the_launch(self):
        with session(["/usr/bin/echo", "ran"], steps=["silent", FINE]) as s:
            head = os.read(s.events, 4096)
            self.assertIn(b"armed", head)
            s.send(SIGTERM)
            if masked(s.source.pid):  # good rows from here on, too late
                s.send(SIGUSR1, s.source.pid)
            self.assertEqual((s.finish(), s.stdout), (2, b""))
            self.assertEqual((s.stops, "launched" in s.said), (["signal"], False))

    def test_sup10_files_and_signals_of_the_worker(self):
        out, write = os.pipe()
        done = subprocess.run([sys.executable, "-IBS", GUARD, "2", "0.1", "/usr/bin/bash", "-c", "echo /proc/self/fd/*; grep SigIgn /proc/self/status; echo $$ /proc/[0-9]*"],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, pass_fds=[write], timeout=5)
        os.close(out)
        os.close(write)
        files, ignored, seen = done.stdout.splitlines()
        self.assertEqual(seen, "2 /proc/1 /proc/2")  # the keeper and itself, under the numbers that it knows
        self.assertNotIn(write, [int(name.rpartition("/")[2]) for name in files.split() if name.rpartition("/")[2].isdigit()])
        self.assertEqual(int(ignored.split()[1], 16) & (1 << signal.SIGXFSZ - 1 | 1 << signal.SIGPIPE - 1), 0)

    def test_sup11_no_launch_without_exec(self):
        for command in ("/nonexistent/launcher", str(HERE / "README.md"), "/usr"):
            with session([command]) as s:
                self.assertEqual(s.finish(), 1)
                names = [event["event"] for event in lines(s.text)]
                self.assertIn("error", names)
                self.assertNotIn("launched", names)

    def test_sup11_launch_is_told_even_if_the_stop_came_first(self):
        """The worker ran, and the keeper finds that out and the stop at the same moment."""
        guard = load()
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.dup2(write, 2)
                os.dup2(os.open("/dev/null", os.O_WRONLY), 1)
                launch = guard.launch

                def slowly(command):
                    worker = launch(command)
                    time.sleep(0.6)  # longer than the lease
                    return worker

                guard.launch = slowly
                os._exit(guard.main(2, 0.1, STUBBORN))
            finally:
                os._exit(99)
        os.close(write)
        with open(read) as file:
            times = {event["event"]: event["t"] for event in lines(file.read()) if event["event"] != "started"}
            said = list(times)
        self.assertEqual((os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), said), (2, ["armed", "launched", "stopping", "stopped", "released"]))
        self.assertLess(times["launched"] + 500 * MS, times["stopping"])  # when it was launched, not when that was known

    def test_sup12_limits_are_checked_first(self):
        for flags, limit, grace in (("-IBS", "1e20", "0.2"), ("-OBS", "-1", "0"), ("-OBS", "nan", "0"), ("-IBS", "2", "nan"), ("-IBS", "0", "0"),
                                    ("-IBS", "inf", "0"), ("-IBS", "1e-10", "0"), ("-OOBS", "0", "0")):
            done = subprocess.run([sys.executable, flags, GUARD, limit, grace, "/usr/bin/echo", "ran"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
            self.assertEqual((done.returncode, done.stdout, b"armed" in done.stderr), (64, b"", False), (flags, limit, grace))

    def test_sup12_one_stop_with_a_long_grace(self):
        """The guard lets the keeper finish the grace period before it takes over."""
        with session(STUBBORN, limit=0.2, grace=1.2) as s:
            self.assertEqual((s.finish(), s.stops, "killing" in s.said), (2, ["limit"], False), s.text)

    def test_sup12_grace_leaves_room_for_the_caller(self):
        with session(["/usr/bin/true"], steps=[FINE], grace=0.3) as s:
            self.assertEqual(s.finish(), 64)

    def test_sup13_killed_keeper_is_recorded(self):
        with session(STUBBORN) as s:
            s.ready()
            self.soon(s.send(SIGKILL, s.keeper()), s, MARGIN)
            self.assertEqual((s.finish(), s.said.get("error", {}).get("text")), (1, "the keeper was ended by signal 9"))


def masked(pid):
    """Whether the source has started to listen for SIGUSR1."""
    for _ in range(500):
        if int(next(line for line in Path(f"/proc/{pid}/status").read_text().splitlines() if line.startswith("SigBlk")).split()[1], 16) >> SIGUSR1 - 1 & 1:
            return True
        time.sleep(0.002)
    return False


def load():
    """The guard under test as a module."""
    spec = importlib.util.spec_from_file_location("guard_under_test", GUARD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


if __name__ == "__main__":
    unittest.main()
