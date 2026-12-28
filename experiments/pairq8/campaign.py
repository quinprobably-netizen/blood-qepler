#!/usr/bin/env python3
"""Build and try the coordinator of experiments/pairq8 inside the box and the tree that check.sh makes.

  campaign.py drill --dev|--release PART    build, then every group of one part of the drill: 0, 1 or all. Part 0 also
                                            checks, lints and unit-tests the coordinator's package
  campaign.py control                       a dev build, and every group that the mutants need, on the unchanged source
  campaign.py mutants SHARD OF              the mutants whose number is SHARD modulo OF, in dev builds
  campaign.py mutants NAME...               these

A mutant is a copy of the coordinator with one change. It counts only if it builds, the drill runs to its end, and the
attempt named here fails for the reason named here. One JSON line for each. Exits 0 only if everything went as expected.
"""
import json, os, re, resource, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OWN = ROOT / "experiments/pairq8"
# two_sh comes last, here and in drill.py. The memory limit is checked against the largest process so far, and q8bind's two.sh starts tools that are not ours, such as nm.
PARTS = {"0": "cuts rounds identity inputs evidence ready results patience pipes clock order arguments killed leftovers stop refusals surprises two_sh".split(),
         "1": ["peers", "hangs"]}
LIMIT = 400  # seconds for one run of the drill, or one build
SUMMARY = re.compile(r"^(\d+)/(\d+) checks in (\d+) attempts\. ", re.M)

MAIN, PAIR, SIDE, LINES, REFERENCE, CLOCK, LOOKOUT = "main.blood", "pair.blood", "side.blood", "lines.blood", "reference.blood", "clock.c", "lookout.c"
MUTANTS = {
    # name: (file, group, what is there, what is there instead, the attempt that has to fail, and why)
    "input-in-one-write": (SIDE, "cuts", "s.sent += n", "s.sent = whole.len()",
        "reference input (cut 0", "late instead of committed"),
    "ready-before-input": (SIDE, "ready", "if s.sent != input || Lookout.unread(s.die) > 0 {", "if Lookout.unread(s.die) > 0 {",
        "the right READY before any input was sent", "the first fault is not 'READY before it had its input' of 0"),
    "input-still-in-the-pipe": (SIDE, "ready", "if s.sent != input || Lookout.unread(s.die) > 0 {", "if s.sent != input {",
        "the right READY from a worker that stops reading", "the first fault is not 'READY before it had its input' of 0"),
    "any-slice": (SIDE, "ready", "if (ready.count, ready.from, ready.fours) != (s.slice.count, s.slice.from, s.slice.fours) {", "if false {",
        'READY with {"from":1}', "the first fault is not 'READY for another slice' of 0"),
    "any-input": (SIDE, "inputs", "if ready.input != s.input {", "if false {",
        "another input for one (cut 0", "the first fault is not 'READY with another input' of 0"),
    "any-address": (LINES, "evidence", "if r.domain < 0 || r.domain > 65535 || r.bus < 0 || r.bus > 255 || r.device < 0 || r.device > 31 {", "if false {",
        'V2-1, READY with "domain":-1 ', "the first fault is not 'a malformed READY' of 0"),
    "any-spelling": (LINES, "ready", "if std.json.encode(r) != text {", "if false {",
        "READY spaced", "the first fault is not 'a malformed READY' of 0"),
    "words-behind-ready": (SIDE, "ready", 'if s.out.len() > end + 1 { return s.blame("it spoke before GO", Span { after: at.after, by: Boot.now() }) }', "",
        "READY twice", "the first fault is not 'it spoke before GO' of 0"),
    "words-before-go": (SIDE, "ready", ' else if n > 0 { s.blame("it spoke before GO", at) }', "",
        "a word behind READY", "the first fault is not 'it spoke before GO' of 0"),  # either of the two: timing decides which
    "mute": (SIDE, "ready", 'if n == 0 { s.close_early("it closed its stdout before GO", at) }', "",
        "die 0: mute ready, while the other one gets ready", "launches (1, 1) instead of (0, 0)"),
    "deaf": (SIDE, "ready", "Lookout.unread(s.die) < 0 {", "false {",
        "die 1: deaf ready, while the other one gets ready (cut 2, first half on die 0", "launches (1, 0) instead of (0, 0)"),
    "go-while-it-closes": (SIDE, "ready", " && s.shut.is_none()) }", ") }",
        "die 1: mute ready, and a moment later the other one gets ready", "launches (1, 1) instead of (0, 0)"),
    "stderr-unread": (SIDE, "results", ' else { s.blame("it said ${s.first_words()}", s.seen(ERR)) }', "",
        "the right result and a word on stderr", "committed instead of rejected"),
    "exit-status-unread": (SIDE, "results", "if exit != (std.sys.Exit.Code { code: 0 }) {", "if false {",
        "the right result and status 1", "committed instead of rejected"),
    "digest-unread": (LINES, "results", "if std.bytes.of_str(heading(result.view_of())).view_of() != answer[..from] {", "if false {",
        "result flipped (cut", "the first fault is not 'not the one named' of 0"),
    "exit-is-enough": (SIDE, "cuts", "s.stuck || (s.exit.is_some() && (s.killed_at != 0 || (!s.out_open && !s.err_open)))", "s.stuck || s.exit.is_some()",
        "reference input (cut 0", "rejected instead of committed"),
    "go-half-taken": (SIDE, "pipes", 'if n != line.len() { s.blame_now("it did not take GO") }', "",
        "no room for the first GO", "the first fault is not 'it did not take GO' of 0"),
    "second-go-anyway": (PAIR, "pipes", "    if may_go(mut a, mut b, mut faults, job, stop) { b.go(", "    if true { b.go(",
        "no room for the first GO", "GO is not (False, False)"),
    "part-of-a-go": (SIDE, "pipes", "s.launched = n > 0", "s.launched = n == line.len()",
        "a part of the first GO", "GO is not (True, False)"),
    "nobody-killed": (SIDE, "evidence", "if s.exit.is_none() { std.sys.Process.kill(s.pid.to_u64(), std.sys.SIGKILL) catch { std.os.Errno { .. } => { s.stuck = true } } }", "",
        "6D, die 0 hangs before READY", "processes left"),
    "helpers-kept-waiting-for": (SIDE, "leftovers", "now on to let go of them. Not from\n            // its end: after a long pause that would be over before anybody has looked for the end of the pipes.\n            s.until = std.num.min(s.until, Boot.now() + GRACE)\n", "\n",
        "a helper holds the pipes", "waited for the helper until the deadline"),
    "go-to-nobody": (SIDE, "leftovers", 'if s.exit is .Some(exit) {', 'if s.exit is .Some(exit) && !s.out_open {',
        "it is gone behind READY, and a helper holds the pipes", "late instead of rejected"),
    "helpers-left": (PAIR, "leftovers", "strays.sweep(a.own_pid(), b.own_pid()) && over", "over",
        "a helper holds the pipes", "processes left"),
    "helpers-wait-for-the-peer": (PAIR, "leftovers", "if over || ((a.has_left(now)", "if over || (over && (a.has_left(now)",
        "die 0 leaves a helper that holds its pipes, and the other one works on", "the helper stayed for the other one"),
    "helpers-of-another-session": (LOOKOUT, "leftovers", "prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) || ", "",
        "die 0 leaves a helper that closes its pipes in another session, and the other one works on", "processes left"),
    "nobody-says-who-is-alive": (SIDE, "leftovers", "s.stuck = found != 0 && now >= s.since + SLACK\n    found == 0 || s.stuck\n", "found == 0 || now >= s.since + SLACK\n",
        "a helper that cannot be killed", "late instead of stuck"),
    "flood-kept": (SIDE, "leftovers", "if s.out.len() <= most { s.out.append_copy", "if s.out.len() >= 0 { s.out.append_copy",
        "it floods stdout after GO", "more than 64 MiB in one process"),
    "flood-kept-until-killed": (SIDE, "killed", "if s.out.len() <= most { s.out.append_copy", "if s.out.len() >= 0 { s.out.append_copy",
        "killed while a worker floods stdout", "more than 64 MiB in one process"),
    "stderr-flood-kept": (SIDE, "leftovers", "if s.err.len() <= MOST_ERR { s.err.append_copy", "if s.err.len() >= 0 { s.err.append_copy",
        "it floods stderr before GO", "more than 64 MiB in one process"),
    "one-die-twice": (PAIR, "identity", "if (one.domain, one.bus, one.device) == (other.domain, other.bus, other.device) {", "if false {",
        "one die twice (cut", "the first fault is not 'both halves are on the die at 0:131:0' of pair"),
    "bus-is-enough": (PAIR, "identity", "if (one.domain, one.bus, one.device) == (other.domain, other.bus, other.device) {", "if one.bus == other.bus {",
        "a die that differs in one part of the address (33 131;34 1)", "rejected instead of committed"),
    # The last look, without one of the things that it looks at.
    "no-last-look-at-a": (PAIR, "ready", "    if !a.launched { let _ = a.look(job.whole.view_of()) }\n", "",
        "die 0: warns ready oops, right before the first GO", "launches (1, 1) instead of (0, 0)"),
    "no-last-look-at-b": (PAIR, "ready", "    let _ = b.look(job.whole.view_of())\n", "",
        "die 1: warns ready oops, right before the first GO", "launches (1, 1) instead of (0, 0)"),
    "no-clock-before-go": (PAIR, "clock", "    weigh(a, b, mut faults, job, stop, false)\n", "    heed(mut faults, stop)\n",
        "time runs out between the two", "GO is not (True, False)"),
    "clock-before-one-go": (PAIR, "clock", "    if may_go(mut a, mut b, mut faults, job, stop) { b.go(", "    if a.is_fit() && b.is_fit() && !is_lost(a, b, faults) { b.go(",
        "time runs out between the two", "committed instead of late"),
    "no-stop-before-go": (PAIR, "stop", "    weigh(a, b, mut faults, job, stop, false)\n", "    if Boot.now() >= job.until - job.reserve { blame(mut faults, \"no GO: too late\", exactly(job.until - job.reserve), true) }\n",
        "right before the first GO", "GO is not (False, False)"),
    "killed-with-go": (PAIR, "patience", "            if !a.launched { a.call_off() }\n            if !b.launched { b.call_off() }\n", "            a.call_off()\n            b.call_off()\n",
        "die 0 works for 1.5 s, and the other one fails", "killed after GO"),
    "never-called-off": (PAIR, "patience", "            if !a.launched { a.call_off() }\n            if !b.launched { b.call_off() }\n", "",
        "a die without GO", "killed is not (False, True)"),
    "reference-unread": (PAIR, "results", "if difference(want, got) is .Some(how) {", 'if difference(want, got) is .Some(how) && how == "" {',
        "result flipped and named again (cut 0", "committed instead of rejected"),
    "halves-swapped": (PAIR, "cuts", "    let whole = std.slice.to_vec(a.result.view_of())\n    whole.append_copy(b.result)\n",
                       "    let whole = std.slice.to_vec(b.result.view_of())\n    whole.append_copy(a.result)\n",
        "reference input (cut 0", "rejected instead of committed"),
    "late-result": (PAIR, "clock", '        if Boot.now() >= job.until { blame(mut faults, "the result was written too late", exactly(job.until), true) }\n', "",
        "time runs out before the result appears", "committed instead of late"),
    "stop-before-result-unread": (PAIR, "stop", "        heed(mut faults, stop)\n        if faults.is_empty()", "        if faults.is_empty()",
        "before the result appears", "committed instead of stopped"),
    "result-seen-early": (PAIR, "killed", 'std.path.join(job.out, ".part")', 'std.path.join(job.out, "result")',
        "killed right before the result appears", "['result']"),
    "faults-backwards": (PAIR, "order", "x.at.by.cmp(y.at.by)", "y.at.by.cmp(x.at.by)",
        "die 0 first, far apart", "faults out of order"),
    "always-sure": (PAIR, "order", "record.ordered = faults.len() < 2 || faults[0].at.by <= faults[1].at.after", "record.ordered = true",
        "both while the whole process is stopped", "it claims to know which one was first"),
    "nobody-on-the-lookout": (LOOKOUT, "order", "            slots[slot].by = by;\n", "",
        "warns go a, and a stop before it", "'told to stop' has the wrong date"),
    "stop-dated-now": (PAIR, "order", "blame(mut faults, TOLD, seen(STOP))", "blame(mut faults, TOLD, exactly(Boot.now()))",
        "warns ready a, and a stop before it", "rejected instead of stopped"),
    "end-dated-now": (SIDE, "order", "s.ended = s.seen(END)", "s.ended = Span { after: s.looked, by: Boot.now() }",
        "leaves go 7, and a stop after it", "stopped instead of rejected"),
    "words-dated-now": (SIDE, "order", 's.blame("it said ${s.first_words()}", s.seen(ERR))', 's.blame_now("it said ${s.first_words()}")',
        "warns go a, and a stop after it", "stopped instead of rejected"),
    "stdout-dated-once": (SIDE, "order", " else { Lookout.again(EACH * s.die + OUT) }", "",
        "says ready x, and a stop after it", "'it spoke' has the wrong date"),
    "deadline-found-late": (SIDE, "clock", "if at.after >= s.until {", "if false {",
        "the time is up, and then a worker fails, both during a pause", "rejected instead of late"),
    "rounded-once": (REFERENCE, "cuts", "        let sum = std.f32.from_bits(std.bytes.load_u32_le(whole, 4 * i))\n        for k in 1..count.to_u64() {\n"
                     "            sum = (sum.to_f64() + std.f32.from_bits(std.bytes.load_u32_le(whole, k * step + 4 * i)).to_f64()).to_f32()\n",
                     "        let sum = std.f32.from_bits(std.bytes.load_u32_le(whole, 4 * i))\n        let wide = sum.to_f64()\n        for k in 1..count.to_u64() {\n"
                     "            wide += std.f32.from_bits(std.bytes.load_u32_le(whole, k * step + 4 * i)).to_f64()\n            sum = wide.to_f32()\n",
        "reference input (cut 2", "rejected instead of committed"),
    "clock-that-sleeps": (CLOCK, "clock", "ask(CLOCK_BOOTTIME, &t)", "ask(CLOCK_MONOTONIC, &t)",
        "time runs out before the first GO", "committed instead of late"),
    "no-clock-at-the-start": (MAIN, "clock", "if Boot.failed() != 0 {", "if false {",
        "no clock from the start (0)", "status 1"),
    "no-clock-later": (PAIR, "clock", "if Boot.failed() != 0 && !has(faults, NO_CLOCK) {", "if false {",
        "the clock fails at go 1 (0)", "committed instead of rejected"),
    "sigpipe-kills": (MAIN, "pipes", "        std.sys.Process.ignore_sigpipe()\n", "",
        "nobody reads the record", "status -13"),
}


def processes():
    return {int(name) for name in os.listdir("/proc") if name.isdigit()}


def call(command, cwd, env=None, most=None):
    """Exit status, or None past the limit, and what it printed. Nothing that it started is left afterwards."""
    before = processes()
    limits = (lambda: resource.setrlimit(resource.RLIMIT_DATA, (most, most))) if most else None
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(list(map(str, command)), cwd=cwd, env=os.environ | (env or {}), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, preexec_fn=limits)
        try:
            rc = p.wait(LIMIT)
        except subprocess.TimeoutExpired:
            rc = None
        end = time.monotonic() + 10
        while (left := processes() - before) and time.monotonic() < end:
            for pid in left:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            p.poll()
            time.sleep(0.01)
        p.wait()
        assert not left, f"processes that do not end: {left}"
        out.seek(0)
        return rc, out.read().decode("utf-8", "replace")


def build(where, mode, pair, *parts):
    where.mkdir()
    rc, output = call(["bash", OWN / "build.sh", mode, pair, *parts], where)
    return rc == 0, output


def drill(where, programs, groups):
    """Exit status, output, and the names of the attempts, by group."""
    lab = where / "lab"
    lab.mkdir()
    for file in (OWN / "test/drill.py", OWN / "test/stand_in.py", ROOT / "validation/panels.py", ROOT / "validation/manifest.json", ROOT / "experiments/q8bind/two.sh"):
        shutil.copy(file, lab)
    (lab / "stand_in.py").chmod(0o700)
    # Attempts are kept in memory: the fake writes a line for every call, and on a busy disk one can take a second.
    memory = "/dev/shm" if os.access("/dev/shm", os.W_OK) else None
    with tempfile.TemporaryDirectory(prefix="pairq8.", dir=memory) as attempts:
        rc, output = call(["/usr/bin/python3", "-IBS", lab / "drill.py", *groups], where, {"BUILD": str(programs), "WORK": f"{attempts}/drill"}, 512 << 20)
        records = Path(attempts, "drill/records.jsonl")
        lines = [json.loads(line) for line in records.read_text().splitlines()] if records.exists() else []
    shutil.rmtree(lab)
    return rc, output, [(r["group"], r["name"]) for r in lines]


def whole(mode, part, scratch):
    good, output = build(scratch / "build", mode, OWN / "pair")
    print(output, flush=True)
    if not good:
        return False
    if part != "1":
        (scratch / "tests").mkdir()
        rc, output = call(["bash", OWN / "build.sh", "tests", OWN / "pair"], scratch / "tests")
        print(output, flush=True)
        if rc != 0:
            return False
    rc, output, _ = drill(scratch, scratch / "build/out", PARTS["1"] + PARTS["0"] if part == "all" else PARTS[part])
    print(output, flush=True)
    found = SUMMARY.search(output)
    return rc == 0 and bool(found) and found[1] == found[2]


def row(told, output, ok):
    print("CASE " + json.dumps(told | {"ok": ok}), flush=True)
    if not ok:
        print(output[-3000:], flush=True)
    return ok


def failures(output):
    """What failed, as (group, text). The text starts with the attempt, and what the coordinator said is behind " | "."""
    return re.findall(r"^FAIL (\w+): (.*)$", output, re.M)


def control(scratch):
    good, output = build(scratch / "build", "--dev", OWN / "pair")
    if not good:
        print(output)
        return []
    results = []
    for group in dict.fromkeys(m[1] for m in MUTANTS.values()):
        began = time.monotonic()
        rc, output, names = drill(scratch, scratch / "build/out", [group])
        wanted = {m[4] for m in MUTANTS.values() if m[1] == group}
        missing = sorted(w for w in wanted if not any(g == group and name.startswith(w) for g, name in names))
        found = SUMMARY.search(output)
        ok = rc == 0 and bool(found) and found[1] == found[2] and int(found[3]) > 0 and not missing and not failures(output)
        results.append(row({"control": group, "rc": rc, "ran": found[0].strip() if found else "", "named": len(wanted), "missing": missing, "s": round(time.monotonic() - began, 1)}, output, ok))
    return results


def mutant(name, scratch, programs):
    file, group, old, new, attempt, reason = MUTANTS[name]
    began, where = time.monotonic(), scratch / name
    pair = where / "changed"
    shutil.copytree(OWN / "pair", pair)
    text = (pair / file).read_text()
    assert text.count(old) == 1, f"{name}: its place in {file} is there {text.count(old)} times"
    (pair / file).write_text(text.replace(old, new))
    good, output = build(where / "build", "--dev", pair, "pair")
    told = {"mutant": name, "group": group, "wanted": [attempt, reason]}
    if not good:
        return row(told | {"rc": "does not build"}, output, False)
    mine = shutil.copytree(programs, where / "programs")
    shutil.copy2(where / "build/out/pair", mine / "pair")
    rc, output, _ = drill(where, mine, [group])
    failed = failures(output)
    named = [text for g, text in failed if g == group and text.startswith(attempt) and reason in text.split(" | ")[0]]
    finished = rc == 1 and SUMMARY.search(output) is not None and "Traceback" not in output
    others = list(dict.fromkeys(text.split(" | ")[0] for _, text in failed))
    told |= {"rc": rc, "finished": finished, "failed": len(failed), "why": named[:1] and named[0][:700], "also": others[:4], "s": round(time.monotonic() - began, 1)}
    shutil.rmtree(where)
    return row(told, output, finished and bool(named))


def mutants(args, scratch):
    if len(args) == 2 and all(a.isdigit() for a in args):
        shard, of = map(int, args)
        assert 0 <= shard < of
        names = list(MUTANTS)[shard::of]
    else:
        assert args and set(args) <= set(MUTANTS), "no such mutant"
        names = args
    good, output = build(scratch / "build", "--dev", OWN / "pair", "fake", "trip", "worker", "input")
    if not good:
        print(output)
        return []
    return [mutant(name, scratch, scratch / "build/out") for name in names]


def main(args):
    if args[:1] not in (["drill"], ["control"], ["mutants"]):
        raise SystemExit(__doc__)
    if os.stat("/proc/self/ns/pid").st_ino == 0xEFFFFFFC:
        raise SystemExit("this kills processes it doesn't know, so it has to run in a PID namespace of its own")
    assert len(MUTANTS) == 56
    print("inputs " + __import__("hashlib").sha256((ROOT / "inputs.sha256").read_bytes()).hexdigest(), flush=True)
    with tempfile.TemporaryDirectory(prefix="pairq8.") as name:
        scratch = Path(name)
        if args[0] == "drill":
            mode, part = args[1:]
            good = whole(mode, part, scratch)
            print(f"{'PASS' if good else 'FAILED'} pairq8 drill {part}, {mode[2:]} build. CPU simulation with the fake library only", flush=True)
            return 0 if good else 1
        results = control(scratch) if args[0] == "control" else mutants(args[1:], scratch)
    print(f"{sum(results)}/{len(results)} as expected", flush=True)
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
