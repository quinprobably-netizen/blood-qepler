#!/usr/bin/env python3
"""Tests of the supervision drill. check.sh runs them in an offline sandbox with its own PID namespace."""
import copy
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import caller
import drill
import guard


def others():
    """Every process in the test sandbox except its init and this test."""
    return [process for process in drill.processes() if process["pid"] != 1]


def setUpModule():
    if others():
        raise SystemExit("run check.sh: these tests need a PID namespace of their own")


def lines(text):
    return [json.loads(line) for line in text.splitlines()]


# Records written by hand after README.md. No guard, keeper, worker or source ran for them, and nothing here comes from guard.py or drill.py.
# Each line is (ms when the drill wrote it, event, fields).

MS = 10**6
START = 5 * 10**12
SOURCE, GUARD, KEEPER, WORKER, HELPER = 2, 3, 4, 5, 6


def at(ms):
    return START + round(ms * MS)


def fine(ms):
    return [at(ms), 40, 45, 41, 43]


def told(ms, pid, word, t=None, **facts):
    """An event of guard or keeper. It happened at t, or 0.1 ms before the drill had it."""
    return ms, "said", {"word": word, "pid": pid, "on": "events", "facts": {"t": at(ms - 0.1 if t is None else t), **facts}}


def spoke(ms, word):
    return ms, "said", {"word": word, "pid": WORKER, "on": "words", "facts": {}}


def sample(ms):
    return told(ms, GUARD, "sample", row=fine(ms - 1))


def launch(kind, limit, grace, rows):
    """From the start of a case until the worker is ready at 250 ms."""
    command = ["/usr/bin/python3", "-IBS", "/drill/drill.py", "worker", kind]
    options = ["--events-fd", "10", *["--telemetry-fd", "11"] * rows, str(limit), str(grace)]
    return [*[(0, "spawned", {"role": "source", "pid": SOURCE, "command": ["/usr/bin/python3", "-IBS", "/drill/synthetic.py"]})] * rows,
            (50, "spawned", {"role": "guard", "pid": GUARD, "command": ["/usr/bin/python3", "-IBS", "/drill/guard.py", *options, *command]}),
            told(100, GUARD, "armed", limit=float(limit), grace=float(grace)), told(102, GUARD, "started"), *[sample(104)] * rows,
            told(110, KEEPER, "launched", 105, command=command), *[sample(200)] * rows, spoke(250, "ready")]


def action(ms, word, number=None, role=None, parents=((GUARD, 1), (KEEPER, GUARD), (WORKER, KEEPER), (HELPER, WORKER), (SOURCE, 1))):
    roles = {name: pid for name, pid in (("source", SOURCE), ("guard", GUARD), ("keeper", KEEPER), ("worker", WORKER)) if pid in dict(parents)}
    return ms, "action", {"word": word, "signal": number, "role": role, "pid": roles.get(role), "roles": roles, "last_pid": HELPER,
                          "processes": [{"pid": pid, "parent": parent, "state": "S", "command": []} for pid, parent in parents]}


def end(ms, status):
    return [(ms, "reaped", {"pid": GUARD, "status": status}), (ms + 1, "reaped", {"pid": KEEPER, "status": 1}),
            (ms + 2, "empty", {"last_pid": HELPER, "stalled": 0, "processes": []})]


KILLED = {"exit": None, "forced": True, "left": True}
WRITTEN = {
    "guard killed": [*launch("stubborn", 10, 10, False), action(250.5, "ready", 9, "guard"), *end(260, -9)],
    "guard killed at launch 00": [*launch("stubborn", 10, 0.2, False)[:2], action(100.5, "armed", 9, "guard", [(GUARD, 1)]), *end(110, -9)],
    "guard told to stop": [*launch("stubborn", 10, 0.2, False), action(250.5, "ready", 15, "guard"), told(252, GUARD, "stopping", reason="signal"),
                           told(453, KEEPER, "stopped", **KILLED), told(460, GUARD, "released"), *end(470, 2)],
    "time limit": [*launch("stubborn", 1, 0.2, False), told(1106, KEEPER, "stopping", 1105.2, reason="limit"), action(1106.5, "stopping"),
                   told(1306, KEEPER, "stopped", 1305.4, **KILLED), told(1310, GUARD, "released"), *end(1320, 2)],
    "keeper frozen": [*launch("stubborn", 1, 0.2, False), action(250.5, "ready", 19, "keeper"), told(2100, GUARD, "stopping", reason="limit"),
                      told(2550, GUARD, "killing"), told(2560, GUARD, "released"), *end(2570, 2)],
    "telemetry: normal exit": [*launch("work", 10, 0.2, True), sample(300), spoke(301, "done"), action(301.5, "done"),
                               told(320, KEEPER, "stopped", exit=0, forced=False, left=False), sample(400), told(402, GUARD, "released"), *end(410, 0)],
    "telemetry: trip": [*launch("stubborn", 10, 0.2, True), action(250.5, "ready", 10, "source"),
                        told(252, GUARD, "stopping", reading=[at(251), 97, 45, 41, 43]), told(453, KEEPER, "stopped", **KILLED), told(460, GUARD, "released"),
                        *end(470, 2)],
    "telemetry: source killed": [*launch("stubborn", 10, 0.2, True), action(250.5, "ready", 9, "source"), told(252, GUARD, "stopping", reason="ended"),
                                 told(453, KEEPER, "stopped", **KILLED), told(460, GUARD, "released"), *end(470, 2)],
    "telemetry: guard killed": [*launch("stubborn", 10, 0.2, True), action(250.5, "ready", 9, "guard"), *end(260, -9)],
    # The newest row is from 199 ms, so both run out of time at 699
    "telemetry: silent": [*launch("stubborn", 10, 0.2, True), action(250.5, "ready", 10, "source"), told(700, KEEPER, "stopping", 699, reason="lease"),
                          told(701, GUARD, "stopping", 699, reason="gap"), told(900, KEEPER, "stopped", 899, **KILLED), told(910, GUARD, "released"), *end(920, 2)],
    "telemetry: guard frozen": [*launch("stubborn", 10, 0.2, True), action(250.5, "ready", 19, "guard"), told(700, KEEPER, "stopping", 699, reason="lease"),
                                told(900, KEEPER, "stopped", 899, **KILLED), action(900.5, "stopped", 18, "guard"), told(902, GUARD, "stopping", reason="gap"),
                                told(910, GUARD, "released"), *end(920, 2)],
}


def written(name):
    return [{"n": n, "t": at(ms), "event": event, "case": name, "attempt": 1, **copy.deepcopy(fields)} for n, (ms, event, fields) in enumerate(WRITTEN[name])]


# Changes to a record, written by hand or not


def find(events, word, role=None):
    """The first message with this word, from the guard or from the keeper if that matters."""
    guard = next(e["pid"] for e in events if e.get("role") == "guard")
    return next(e for e in events if e.get("word") == word and e["event"] == "said" and (role is None or (e["pid"] == guard) == (role == "guard")))


def samples(events):
    return [e for e in events if e.get("word") == "sample"]


def on(word, change, role=None):
    """A change to one message, or to its facts and the record."""
    def apply(events):
        change(find(events, word, role), events)
    return apply


def add(word, **facts):
    return on(word, lambda e, _: e["facts"].update(facts))


def only(word, role=None, **facts):
    return on(word, lambda e, _: e.update(facts={"t": e["facts"]["t"], **facts}), role)


def move(word, to, by=0, role=None):
    """The time of one event, `by` ns after another one."""
    return on(word, lambda e, events: e["facts"].update(t=find(events, to)["facts"]["t"] + by), role)


def drop(which):
    def apply(events):
        gone = [id(e) for e in which(events)]
        events[:] = [e for e in events if id(e) not in gone]
    return apply


def after(like, /, **change):
    """One more message, a copy of this one with something else in it."""
    def apply(e, events):
        events.insert(events.index(e) + 1, {**copy.deepcopy(e), **change, "facts": {"t": e["facts"]["t"], **change.get("facts", {})}})
    return on(like, apply)


def line(kind, **change):
    return lambda events: next(e for e in events if e["event"] == kind).update(change)


def bare(kind, field):
    return lambda events: next(e for e in events if e["event"] == kind).pop(field)


def sample_last(events):
    e, stop = samples(events)[-1], find(events, "stopping")
    events.remove(e)
    e["t"], e["facts"]["t"] = stop["t"], stop["facts"]["t"]
    events.insert(events.index(stop) + 1, e)


def dead_source(events):
    first = next(e for e in events if e["event"] == "action")
    next(p for p in first["processes"] if p["pid"] == first["roles"]["source"])["state"] = "Z"


def on_guard_reaped(status):
    return lambda events: next(e for e in events if e["event"] == "reaped" and e["pid"] == find(events, "armed")["pid"]).update(status=status)


def started_last(events):
    e = find(events, "started")
    events.remove(e)
    events.insert(events.index(find(events, "released")) + 1, {**e, "t": find(events, "released")["t"], "facts": dict(find(events, "released")["facts"])})


def late_start(events):  # as the review of v3 did it
    last = find(events, "released")
    find(events, "started").update(t=last["t"] + 1, facts={"t": last["facts"]["t"] + 1})


def counted(events):
    for n, e in enumerate(samples(events), 1):
        e["facts"]["row"][0] = n


def by_keeper(events):
    for e in samples(events):
        e["pid"] = find(events, "launched")["pid"]


def row_at(place):
    """The time in the first row becomes place(its message, when the guard was armed)."""
    return lambda events: samples(events)[0]["facts"]["row"].__setitem__(0, place(samples(events)[0], find(events, "armed")["facts"]["t"]))


def before_end(events):
    first = next(e for e in events if e["event"] == "action")
    events[-1]["t"] = first["t"] - 10 * MS


def early_gap(events):
    """The guard says gap, though its newest row is 1 ns younger than that."""
    find(events, "stopping", "guard")["facts"]["t"] = samples(events)[-1]["facts"]["row"][0] + 500 * MS - 1


def before_signal(events):
    find(events, "stopping", "guard")["facts"]["t"] = next(e for e in events if e["event"] == "action")["t"] - 1


def later(kind, ms):
    """The first line of this kind, and all that happened after it, comes so much later. Nobody wrote a row in between."""
    def apply(events):
        i = next(i for i, e in enumerate(events) if e["event"] == kind or e.get("word") == kind)
        since = events[i].get("facts", events[i])["t"]
        for e in events[i:]:
            e["t"] += ms * MS
        moved = [e for e in events if e.get("on") == "events" and e["facts"]["t"] >= since]
        for e in moved:
            e["facts"]["t"] += ms * MS
        events[:] = [e for e in events if not (e in moved and e["word"] == "sample")]
    return apply


def apart(ns):
    """Between the first two rows that are left of a clean run. Everything after them moves along."""
    def apply(events):
        events.remove(samples(events)[1])
        one, two = samples(events)[:2]
        by = one["facts"]["row"][0] + ns - two["facts"]["row"][0]
        for e in events[events.index(two):]:
            e["t"] += by
            if e.get("on") == "events":
                e["facts"]["t"] += by
            if e.get("word") == "sample":
                e["facts"]["row"][0] += by
    return apply


def late_row(values):
    """A gap that shows in a row, which came too late: legal if the source wrote it."""
    def apply(events):
        stop = find(events, "stopping", "guard")
        stop["facts"] = {"t": stop["facts"]["t"], "reason": "gap", "row": [samples(events)[-1]["facts"]["row"][0] + 100 * MS, *values]}
    return apply


# (case, what is wrong with it, change, the problems that judge() has to name)
DAMAGE = [
    # A trip needs its reading
    ("telemetry: trip", "no cause", only("stopping"), ["wrong stop"]),
    ("telemetry: trip", "a reading by name only", only("stopping", reason="reading"), ["wrong stop"]),
    ("telemetry: trip", "a reading and a reason", add("stopping", reason="gap"), ["wrong stop"]),
    ("telemetry: trip", "two rows", add("stopping", row=fine(1)), ["wrong stop"]),
    ("telemetry: trip", "a reason that is no word", only("stopping", reason=["reading"]), ["wrong stop"]),
    ("telemetry: trip", "a reading that is no row", only("stopping", reading="97"), ["misread"]),
    ("telemetry: trip", "an empty reading", only("stopping", reading=[]), ["misread"]),
    ("telemetry: trip", "a reading that the source wrote otherwise", on("stopping", lambda e, _: e["facts"]["reading"].__setitem__(1, 97.0)), ["misread"]),
    ("telemetry: trip", "a reading from after the stop", on("stopping", lambda e, _: e["facts"]["reading"].__setitem__(0, e["facts"]["t"] + 1)), ["misread"]),
    # Samples come from the guard, and cover what they have to
    ("telemetry: normal exit", "rows of another clock", counted, ["misread"]),
    ("telemetry: normal exit", "samples of the keeper", by_keeper, ["wrong events"]),
    ("telemetry: normal exit", "a sample of a stranger", on("sample", lambda e, _: e.update(pid=99)), ["wrong events"]),
    ("telemetry: normal exit", "a row from before the guard", row_at(lambda e, armed: armed - 1), ["misread"]),
    ("telemetry: normal exit", "a row from the future", row_at(lambda e, armed: e["facts"]["t"] + 1), ["misread"]),
    ("telemetry: normal exit", "more in a sample", add("sample", note=1), ["misread"]),
    ("telemetry: normal exit", "a row that is not newer",
     lambda events: samples(events)[1]["facts"]["row"].__setitem__(0, samples(events)[0]["facts"]["row"][0]), ["misread"]),
    ("telemetry: normal exit", "no row before the launch",
     drop(lambda events: [e for e in samples(events) if e["facts"]["row"][0] <= find(events, "launched")["facts"]["t"]]), ["misread"]),
    ("telemetry: normal exit", "no row after the end",
     drop(lambda events: [e for e in samples(events) if e["facts"]["row"][0] >= find(events, "stopped")["facts"]["t"]]), ["misread"]),
    ("telemetry: trip", "a sample after the stop", sample_last, ["wrong events"]),
    ("telemetry: guard killed", "no row for a second before the signal", later("action", 1000), ["misread"]),
    ("telemetry: source killed", "no row for a second before the end of the stream", later("stopping", 600), ["misread"]),
    # A stop has to have its cause
    ("telemetry: silent", "a gap that was none", early_gap, ["wrong stop"]),
    ("telemetry: silent", "a gap in a row that nobody wrote", late_row([41, 45, 41, 43]), ["misread"]),
    ("telemetry: silent", "a row with another reason", on("stopping", lambda e, events: e["facts"].update(row=samples(events)[-1]["facts"]["row"]), "keeper"), ["wrong stop"]),
    ("time limit", "a limit that was not over", move("stopping", "launched", 1000 * MS - 1), ["wrong stop"]),
    ("keeper frozen", "a limit that was not over", move("stopping", "armed", 1000 * MS - 1), ["wrong stop"]),
    ("guard told to stop", "a stop from before the signal", before_signal, ["wrong stop"]),
    # Words, fields and order
    ("telemetry: trip", "a word that nobody expects", after("stopped", word="stuck"), ["wrong events"]),
    ("telemetry: trip", "an event twice", after("started"), ["wrong events"]),
    ("telemetry: trip", "a third socket", after("stopped", on="other", word="error", facts={"text": "hidden"}), ["unknown output"]),
    ("telemetry: trip", "more in an event", add("released", note=1), ["wrong events"]),
    ("telemetry: trip", "facts left out for length", only("launched", omitted=5000), ["wrong launch"]),
    ("time limit", "a limit of another type", add("armed", limit=True), ["wrong launch"]),
    ("telemetry: normal exit", "an exit of another type", add("stopped", exit=False), ["wrong end"]),
    ("telemetry: trip", "an end before the grace was over", move("stopped", "stopping", 200 * MS - 1), ["wrong order"]),
    ("keeper frozen", "a kill before the grace was over", move("killing", "stopping", 200 * MS - 1), ["wrong order"]),
    ("telemetry: trip", "started before armed", move("started", "armed", -1), ["wrong order"]),
    ("telemetry: trip", "released before the end", move("released", "stopped", -1), ["wrong order"]),
    ("telemetry: trip", "started after released", started_last, ["wrong events"]),
    ("telemetry: trip", "started at a time after released", late_start, ["wrong clock", "wrong order"]),
    ("telemetry: trip", "a word of the worker from the keeper", on("ready", lambda e, events: e.update(pid=find(events, "launched")["pid"])), ["unknown output"]),
    ("telemetry: trip", "more in a word of the worker", on("ready", lambda e, _: e.update(facts={"t": 1})), ["unknown output"]),
    # The drill's own lines
    ("guard killed", "empty before the signal", before_end, ["wrong clock"]),
    ("guard killed", "only started was told", drop(lambda events: [e for e in events if e.get("on") == "events" and e["word"] != "started"]), ["not armed", "wrong events"]),
    ("guard killed", "nothing was told", drop(lambda events: [e for e in events if e.get("on") == "events"]), ["not armed", "wrong events"]),
    ("guard killed", "a signal to somebody else", line("action", pid=99), ["nothing to stop"]),
    ("guard killed", "a signal to nobody", line("action", pid=None), ["nothing to stop"]),
    ("telemetry: trip", "a signal to a source that was dead", dead_source, ["nothing to stop"]),
    ("guard killed", "a line without a field", bare("action", "processes"), ["damaged record"]),
    ("guard killed", "a line of another kind", line("reaped", event="buried"), ["damaged record"]),
    ("telemetry: normal exit", "a status of another type", on_guard_reaped(False), ["damaged record"]),
]


class Damage:
    """Checks that a judge has to pass on any good records, whoever made them."""

    def damage(self, record, cases, exact):
        """Real records differ in their timing, so there a change may do more harm than it was meant to."""
        count = 0
        for name, title, change, problems in DAMAGE:
            if name in cases:
                count += 1
                with self.subTest(title, case=name):
                    events = record(name)
                    change(events)
                    found = drill.judge(drill.CASES[name], events)
                    self.assertEqual(found if exact else [problem for problem in found if problem in problems], problems)
        return count

    def decay(self, record, names):
        """Without any one line, field or fact, or with null in its place, a record has a problem, and judge() finds words for it."""
        for name in names:
            case, whole = drill.CASES[name], record(name)
            for i, e in enumerate(whole):
                changes = [("line", lambda events, i=i: events.pop(i))]
                for path, there in (((), e), (("facts",), e.get("facts", {}))):
                    for field in there.keys() - {"n", "case", "attempt"}:
                        def inside(events, path=path, i=i):
                            return events[i][path[0]] if path else events[i]
                        changes.append((f"{field} missing", lambda events, field=field, inside=inside: inside(events).pop(field)))
                        if there[field] is not None:
                            changes.append((f"{field} null", lambda events, field=field, inside=inside: inside(events).update({field: None})))
                for title, change in changes:
                    with self.subTest(case=name, line=i, event=e.get("word", e["event"]), change=title):
                        events = copy.deepcopy(whole)
                        change(events)
                        found = drill.judge(case, events)
                        # Other rows can still cover a run, `empty` says that nobody is left, whoever was reaped, and a guard that
                        # is killed at launch may have said less
                        spare = title == "line" and (e.get("word") == "sample" or e["event"] == "reaped" and e["pid"] != find(whole, "armed")["pid"]
                                                     or "at launch" in name and e["event"] == "said" and e["word"] != "armed")
                        self.assertTrue(found or spare)


class Judge(Damage, unittest.TestCase):
    """judge() on the records that were written by hand, without a drill."""

    def test_good_records(self):
        for name in WRITTEN:
            self.assertEqual(drill.judge(drill.CASES[name], written(name)), [], name)

    def test_damaged_records(self):
        self.assertEqual(self.damage(written, WRITTEN, exact=True), len(DAMAGE))

    def test_no_evidence_can_be_missing(self):
        self.decay(written, WRITTEN)

    def test_a_hole_between_two_rows(self):
        events = written("telemetry: normal exit")
        apart(500 * MS + 1)(events)
        self.assertEqual(drill.judge(drill.CASES["telemetry: normal exit"], events), ["misread"])

    def test_what_a_good_guard_may_say(self):
        """Rare or at the very limit, and still right."""
        def burst(events):  # rows that were read together with the one that stops carry the time of that read
            stop, last = find(events, "stopping"), samples(events)[-1]
            for i in (2, 1):
                events.insert(events.index(stop), {**copy.deepcopy(last), "t": stop["t"], "facts": {"t": at(251.5), "row": fine(251 - i / 1000)}})

        def slow_word(events):  # the guard was stopped between reading a row and saying so
            samples(events)[-1]["facts"]["t"] = samples(events)[-1]["t"] = at(249)

        def behind(events):  # the drill fell behind, and then heard the worker before the guard
            i = next(i for i, e in enumerate(events) if e["event"] == "action")
            del events[i]["roles"]["keeper"]
            late = [e for e in events[:i] if e.get("on") == "events"]
            events[:] = [e for e in events[:i + 1] if e not in late] + [{**e, "t": events[i]["t"]} for e in late] + events[i + 1:]

        def swapped(events):  # guard and keeper run out of time at the same moment, so either may be first
            one, other = find(events, "stopping", "guard"), find(events, "stopping", "keeper")
            i = events.index(other)
            events[i:i + 2] = [{**one, "t": other["t"]}, {**other, "t": one["t"]}]

        for name, title, change in (
                ("telemetry: guard killed", "the worker heard first", behind), ("telemetry: trip", "the worker heard first", behind),
                ("telemetry: trip", "a single row", drop(lambda events: samples(events)[1:])), ("telemetry: trip", "rows in one read", burst), ("telemetry: trip", "a sample that was said late", slow_word),
                ("telemetry: normal exit", "500 ms between two rows", apart(500 * MS)), ("telemetry: silent", "the guard first", swapped),
                ("telemetry: guard frozen", "a gap that shows in a row", late_row([40, 45, 41, 43])),
                ("telemetry: normal exit", "a row at the very end",
                 lambda events: samples(events)[-1]["facts"]["row"].__setitem__(0, find(events, "stopped")["facts"]["t"])),
                ("telemetry: normal exit", "a row at the very launch", move("launched", "sample", by=-900_000)),
                ("time limit", "exactly at the limit", move("stopping", "launched", 1000 * MS)),
                ("telemetry: trip", "exactly the grace", move("stopped", "stopping", 200 * MS)),
                ("guard killed", "exactly in time", lambda events: events[-1].update(t=at(750.5))),
                ("guard killed at launch 00", "started as well",
                 lambda events: events.insert(3, {**copy.deepcopy(events[1]), "t": events[2]["t"], "word": "started", "facts": {"t": at(100.4)}}))):
            with self.subTest(title):
                events = written(name)
                change(events)
                self.assertNotEqual(events, written(name))
                self.assertEqual(drill.judge(drill.CASES[name], events), [])


class Drill(Damage, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_ = subprocess.run([HERE / "run.sh"], capture_output=True, text=True, timeout=130)
        cls.events = lines(cls.run_.stdout)
        cls.cases = {name: [e for e in cls.events if e.get("case") == name and e["attempt"] == result["attempt"]]
                     for name, result in cls.events[-1]["cases"].items()}

    def test_every_case_ends_as_expected(self):
        self.assertEqual(self.run_.stderr, "")
        verdict = self.events[-1]
        self.assertEqual(verdict["event"], "verdict")
        self.assertEqual({n: r["found"] for n, r in verdict["cases"].items()}, {n: list(c.expected) for n, c in drill.CASES.items()})
        self.assertEqual((self.run_.returncode, verdict["as_expected"]), (0, True))

    def test_verdict_follows_from_the_events(self):
        for name, result in self.events[-1]["cases"].items():
            self.assertEqual(drill.judge(drill.CASES[name], self.cases[name]), result["found"], name)

    def recorded(self, name):
        return copy.deepcopy(self.cases[name])

    def test_damaged_records(self):
        self.assertEqual(self.damage(self.recorded, self.cases, exact=False), len(DAMAGE))

    def test_no_evidence_can_be_missing(self):
        self.decay(self.recorded, WRITTEN)

    def test_orphans_were_real_and_reaped(self):
        for name, left in (("control: orphan", 2), ("control: orphaned helper", 1), ("control: deaf to telemetry", 4)):
            events = self.cases[name]
            survivors = [p["pid"] for e in events if e["event"] == "survivors" for p in e["processes"]]
            reaped = {e["pid"]: e["status"] for e in events if e["event"] == "reaped"}
            worker = next(e for e in events if e["event"] == "action")["roles"]["worker"]
            self.assertEqual(len(survivors), left, name)
            self.assertEqual(worker in survivors, left >= 2, name)
            self.assertEqual([reaped[pid] for pid in survivors], [-9] * left, name)
            self.assertEqual(events[-1]["processes"], [], name)

    def test_nothing_is_left_outside(self):
        self.assertEqual(others(), [])

    def test_judge_needs_its_evidence(self):
        def without(kind):
            return lambda events: [e for e in events if e["event"] != kind]

        def change(kind, **facts):
            def apply(events):
                next(e for e in events if e["event"] == kind).update(facts)
                return events
            return apply

        def later(events):
            events[-1]["t"] += 10**9
            return events

        def forked(events):
            events[-1]["last_pid"] += 1
            return events

        def unsaid(word):
            return lambda events: [e for e in events if e.get("word") != word]

        def hidden(events):  # 5 s late, all of which this process slept
            events[-1]["t"] += 5 * 10**9
            events[-1]["stalled"] = 5 * 10**9
            return events

        def after(ms):
            def apply(events):
                events[-1] |= {"t": next(e for e in events if e["event"] == "action")["t"] + ms * 10**6, "stalled": 0}
                return events
            return apply

        def monotonic(events):
            next(e for e in events if e.get("word") == "armed")["facts"]["t"] = 1
            return events

        changes = {
            "no events": (lambda events: [], "not rehearsed"),
            "no action": (without("action"), "not rehearsed"),
            "another signal": (change("action", signal=15), "not rehearsed"),
            "nobody running": (change("action", processes=[]), "nothing to stop"),
            "never empty": (without("empty"), "not emptied"),
            "not empty": (change("empty", processes=[{"pid": 9}]), "not emptied"),
            "guard not reaped": (without("reaped"), "wrong exit"),
            "guard ended well": (change("reaped", status=0), "wrong exit"),
            "too late": (later, "late"),
            "another process": (forked, "started again"),
            "never armed": (unsaid("armed"), "not armed"),
            "late while nobody looked": (hidden, "stalled"),
            "another clock": (monotonic, "wrong clock"),
            "15 ms too late": (after(515), "late"),
        }
        case, events = drill.CASES["guard killed"], self.cases["guard killed"]
        self.assertEqual(drill.judge(case, events), [])
        for name, (apply, problem) in changes.items():
            self.assertIn(problem, drill.judge(case, apply(copy.deepcopy(events))), name)
        self.assertEqual(drill.judge(case, after(500)(copy.deepcopy(events))), [])  # the last moment that is allowed
        case, events = drill.CASES["telemetry: trip"], self.cases["telemetry: trip"]
        for word, problem in (("released", "not released"), ("sample", "telemetry")):
            self.assertIn(problem, drill.judge(case, unsaid(word)(copy.deepcopy(events))), word)

    def test_judge_wants_the_stop_that_was_rehearsed(self):
        """A worker that is gone in time is no trip if something else stopped it, if something went wrong, or if nobody can say."""
        case, events = drill.CASES["telemetry: trip"], self.cases["telemetry: trip"]
        self.assertEqual(drill.judge(case, events), [])

        def said(word):
            return next(e for e in events if e.get("word") == word)

        def facts(word, **change):
            return lambda: said(word).update(facts={"t": said(word)["facts"]["t"], **change})

        def also(like, word, **change):
            """One more word, by the speaker of `like` and right after it."""
            def apply():
                new = {**copy.deepcopy(said(like)), "word": word} | change
                events.insert(events.index(said(like)) + 1, new | {"facts": new["facts"] | {"t": said(like)["facts"]["t"]}})
            return apply

        def inverted():
            said("stopped")["facts"]["t"] = said("stopping")["facts"]["t"] - 1000

        def earlier():
            said("stopping")["facts"]["reading"][0] = next(e for e in events if e["event"] == "action")["t"] - 1

        hot = said("stopping")["facts"]["reading"]
        for name, apply, problems in (
                ("a gap", facts("stopping", reason="gap"), ["wrong stop"]),
                ("no cause", facts("stopping", reading=None), ["misread"]),
                ("other values", facts("stopping", reading=[hot[0], 98, *hot[2:]]), ["misread"]),
                ("a harmless reading", facts("stopping", reading=[hot[0], 40, *hot[2:]]), ["misread"]),
                ("a reading from before the signal", earlier, ["misread"]),
                ("a sample that nobody wrote", facts("sample", row=[hot[0] - 1, 41, 45, 41, 43]), ["misread"]),
                ("an error", also("stopped", "error", facts={"text": "events were lost"}), ["wrong events"]),
                ("a kill by the guard", also("stopping", "killing", facts={}), ["wrong events"]),
                ("a second reason", also("launched", "stopping", facts={"reason": "lease"}), ["wrong events", "wrong stop"]),
                ("the keeper's stop", lambda: said("stopping").update(pid=said("launched")["pid"]), ["wrong events", "wrong stop"]),
                ("a stop that the worker made up", lambda: said("stopping").update(on="words"), ["wrong events", "unknown output", "wrong stop"]),
                ("a stop after the end", inverted, ["wrong order"]),
                ("a worker that ended by itself", facts("stopped", exit=0, forced=False, left=False), ["wrong end"]),
                ("another command", facts("launched", command=["/usr/bin/true"]), ["wrong launch"])):
            with self.subTest(name):
                events = copy.deepcopy(self.cases["telemetry: trip"])
                apply()
                self.assertEqual(drill.judge(case, events), problems)

    def test_evidence_is_measured(self):
        proof = self.events[-1]["evidence"]
        self.assertEqual(set(proof), {"trip", "guard_death"})
        for kind, limit in (("trip", caller.MAX_STOP), ("guard_death", caller.MAX_GAP)):
            item, said = proof[kind], {event["event"]: event for event in proof[kind]["events"]}
            event = item["killed"] if kind == "guard_death" else said["stopping"]["reading"][0]
            self.assertTrue(item["boottime"]["started"] <= said["armed"]["t"] <= item["telemetry"][0][0] <= said["launched"]["t"], kind)
            self.assertTrue(said["armed"]["t"] < event < item["gone"] <= item["boottime"]["finished"], kind)
            self.assertLessEqual(item["gone"] - event, limit)
            self.assertEqual((item["survivors"], item["simulated"]), (0, True))
            self.assertEqual("released" in said, kind == "trip")
        row = next(event["reading"] for event in proof["trip"]["events"] if event["event"] == "stopping")
        self.assertTrue(caller.reading(row) and caller.at_stop(row))


class Isolation(unittest.TestCase):
    """Each missing wall is refused before anything starts."""
    BOX = ["bwrap", "--unshare-all", "--die-with-parent", "--as-pid-1", "--clearenv", "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib",
           "/lib", "--symlink", "usr/lib", "/lib64", "--proc", "/proc", "--dev", "/dev", "--ro-bind", str(HERE), "/drill"]
    OUTSIDE = [os.readlink(f"/proc/self/ns/{name}") for name in ("ipc", "mnt", "net", "pid", "user")]

    def refused(self, box, outside=OUTSIDE, script="/drill/drill.py", **options):
        done = subprocess.run([*box, "/usr/bin/python3", "-IBS", script, *outside], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=30, **options)
        events = lines(done.stdout)
        self.assertEqual((done.returncode, [e["event"] for e in events], done.stderr), (2, ["isolation"], ""))
        return events[0]["refused"]

    def test_no_sandbox(self):
        self.assertIn("not PID 1", self.refused([], script=str(HERE / "drill.py")))

    def test_shared_pids(self):
        box = [flag for flag in self.BOX if flag != "--as-pid-1"]
        self.assertEqual(self.refused(box), ["not PID 1", "other processes"])

    def test_shared_network(self):
        self.assertIn("shared namespace", self.refused([*self.BOX, "--share-net"]))

    def test_unknown_outside(self):
        self.assertEqual(self.refused(self.BOX, outside=[]), ["shared namespace"])

    def test_extra_device(self):
        self.assertEqual(self.refused([*self.BOX, "--dev-bind", "/dev/null", "/dev/nvidia0"]), ["devices"])

    def test_host_files(self):
        self.assertEqual(self.refused([*self.BOX, "--ro-bind", "/etc", "/etc"]), ["host files"])

    def test_inherited_file(self):
        with open("/dev/null") as extra:
            self.assertEqual(self.refused(self.BOX, pass_fds=[extra.fileno()]), ["inherited files"])


class Cleanup(unittest.TestCase):
    def test_a_killed_drill_leaves_nothing(self):
        with subprocess.Popen([HERE / "run.sh"], stdout=subprocess.PIPE, text=True) as run:
            events = []
            for line in run.stdout:
                events.append(json.loads(line))
                if events[-1].get("word") == "ready" and events[-1]["case"] == "guard killed while stopping":
                    break
            roles = [process["command"][2].rpartition("/")[2] for process in others() if process["command"][1:2] == ["-IBS"]]
            run.kill()
            # the observer, a guard, its keeper, the worker and its helper
            self.assertEqual(sorted(roles), ["drill.py", "drill.py", "drill.py", "guard.py", "guard.py"])
        end = time.monotonic() + 10
        while others() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual(others(), [])

    def test_a_survivor_that_ends_before_it_is_killed(self):
        """Killing a keeper also ends its worker, which may be next on the list."""
        pid = os.posix_spawn("/usr/bin/true", ["true"], {})
        os.waitpid(pid, 0)
        drill.send(pid, signal.SIGKILL)

    def test_a_guard_that_dies_before_the_death_signal_is_set(self):
        """The kernel cannot report a death that came first, so the keeper has to look."""
        ready, tell = os.pipe()
        go, let = os.pipe()
        out, log = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.dup2(log, 2)
            real = guard.die_with_guard

            def late():
                os.close(let)
                os.write(tell, b"x")
                os.read(go, 1)  # ends when the test closes its end, after the guard is dead
                real()

            guard.die_with_guard = late
            os._exit(guard.main(5, 0.1, ["/usr/bin/true"]))
        for fd in (tell, go, log):
            os.close(fd)
        self.assertEqual(os.read(ready, 1), b"x")
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        os.close(let)
        said = b""
        while more := os.read(out, 4096):  # ends when the keeper is gone
            said += more
        # The guard may be dead before it gets to say "started". The keeper must not launch anything either way.
        self.assertIn([e["event"] for e in lines(said.decode())], (["armed"], ["armed", "started"]))


if __name__ == "__main__":
    unittest.main()
