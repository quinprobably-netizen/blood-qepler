#!/usr/bin/env python3
"""Run the deliberate bugs of mutants.py in a machine that already isolates this job, and keep why each one failed.

  campaign.py SHARD OF     every group on the unchanged source, then every OF-th variant, from SHARD on
  campaign.py sum LOG...   whether these logs together are one whole campaign on one set of files

The edits, the group that has to notice and what it has to say come from mutants.py, the verdict from judge.py. Only the
edits that have such words run here: those of bind/{run,fault,claims}.blood, of the launch contract, and of the checks
binary.py and steps.sh. Everything is a development build in a tree, a home and a cache of its
own. Nothing here changes the files that this job was given.

A variant is caught only if its programs were built, judge.py ran to its end, and exactly the named group failed, with
the message that mutants.py has for it. Otherwise it is
  survived   the group passed
  timeout    the limit here ended it
  broken     no verdict: a build that failed, or a check outside judge.py
  other      the group failed, but not for the expected reason. A deadline or a crash elsewhere ends here too
None of these counts, and one of them is enough for status 1.
"""
import concurrent.futures, hashlib, importlib.util, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path

ROOT, OWN = Path(__file__).resolve().parent, "experiments/swapbind"
GROUPS = ("review", "good", "faults", "table", "copies", "pairs", "answers", "places", "images", "damage", "stale", "stops", "latched", "sizes", "requests", "binaries", "signatures", "endings")
COUNT, LIMIT = 61, 240
told = threading.Lock()


def edits():
    """-> [(title, group, why, (file, old, new))], the unchanged source first"""
    spec = importlib.util.spec_from_file_location("mutants", ROOT / OWN / "mutants.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    kept = [(title, group, m.WHY.get(title), edit) for title, group, edit in m.ALL if title in m.WHY or not edit[1]]
    assert len(kept) == COUNT and not kept[0][3][1] and all(why and edit[1] and group in GROUPS for _, group, why, edit in kept[1:])
    return kept


def inputs(): return [line.split("  ")[1] for line in (ROOT / "inputs.sha256").read_text().splitlines()]


def run(d, *groups, edit=None):
    """-> the exit status, or None past the limit, and everything that was printed"""
    for name in inputs():
        (d / "tree" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, d / "tree" / name)
    if edit:
        name, old, new = edit
        file = d / "tree" / OWN / name
        text = file.read_text()
        assert text.count(old) == 1 and old != new
        file.write_text(text.replace(old, new))
    for name in ("home", "cache", "tmp"): (d / name).mkdir()
    env = {**os.environ, "HOME": f"{d}/home", "XDG_CACHE_HOME": f"{d}/cache", "TMPDIR": f"{d}/tmp", "RAYON_NUM_THREADS": "2"}
    with open(d / "out", "w+b") as out:
        p = subprocess.Popen(["bash", f"{d}/tree/{OWN}/steps.sh", "--judge", *groups], env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try: rc = p.wait(LIMIT)
        except subprocess.TimeoutExpired: rc = None
        # Whatever is left of it goes too.
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        p.wait()
        out.seek(0)
        return rc, out.read().decode("utf-8", "replace")


def judged(output):
    """-> [(ok or FAILED, group, the rest of what it said)], and how many groups failed by the last line, or None"""
    end = re.search(r"^\d+ processes, (\d+) groups failed\. CPU simulation only\n\Z", output, re.M)
    if not end: return [], None
    parts = re.split(r"^(ok|FAILED)  +(\w+): ", output[:end.start()], flags=re.M)
    return [(parts[i], parts[i + 1], parts[i + 2].strip()) for i in range(1, len(parts), 3)], int(end[1])


def say(row, output=""):
    with told:
        print("CASE " + json.dumps(row), flush=True)
        if not row["ok"]: print(output[-3000:], flush=True)
    return row["ok"]


def control():
    """Every group on the unchanged source. It has to say what expected.txt has, line for line, so a missing one is noticed too."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="control.") as name:
        rc, output = run(Path(name), *GROUPS)
        groups, failed = judged(output)
        want = (ROOT / "expected.txt").read_text()
        ok = rc == 0 and failed == 0 and [(s, g) for s, g, _ in groups] == [("ok", g) for g in GROUPS] and output.endswith("\n" + want)
    return say({"control": len(groups), "rc": rc, "ok": ok, "s": round(time.monotonic() - start, 1)}, output)


def variant(number, title, group, expected, edit):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"variant-{number}.") as name:
        rc, output = run(Path(name), group, edit=edit if edit[1] else None)
        groups, failed = judged(output)
        why = groups[0][2] if len(groups) == 1 else ""
        if rc is None: verdict = "timeout"
        elif len(groups) != 1 or groups[0][1] != group: verdict = "broken"
        elif (rc, failed, groups[0][0]) == (0, 0, "ok"): verdict = "survived"
        elif (rc, failed, groups[0][0]) != (1, 1, "FAILED"): verdict = "broken"
        else: verdict = "caught" if expected and re.match(expected, why) else "other"
    row = {"n": number, "title": title, "group": group, "verdict": verdict, "ok": verdict == ("caught" if edit[1] else "survived"), "s": round(time.monotonic() - start, 1), "why": why[:700]}
    return say(row, output)


def shard(which, of):
    assert 0 <= which < of
    everything = edits()
    mine = range(which, COUNT, of)
    print(f"SHARD {which} {of} inputs {hashlib.sha256((ROOT / 'inputs.sha256').read_bytes()).hexdigest()}", flush=True)
    if not control(): return print("the unchanged source does not pass, so no variant ran") or 1
    with concurrent.futures.ThreadPoolExecutor(2) as pool: results = list(pool.map(lambda n: variant(n, *everything[n]), mine))
    print(f"{sum(results)}/{len(mine)} as expected", flush=True)
    return not all(results) or len(results) != len(mine)


def total(*logs):
    rows, heads, controls = [], [], 0
    for log in logs:
        text = Path(log).read_text()
        heads += re.findall(r"^SHARD (\d+) (\d+) inputs (\w{64})$", text, re.M)
        cases = [json.loads(line) for line in re.findall(r"^CASE (.*)$", text, re.M)]
        controls += sum("control" in c and c["ok"] and c["control"] == len(GROUPS) for c in cases)
        rows += [c for c in cases if "n" in c]
    of = int(heads[0][1]) if heads else 0
    problems = [text for bad, text in (
        (sorted(int(h[0]) for h in heads) != list(range(of)) or len({h[1:] for h in heads}) != 1, "not every shard once, on the same files"),
        (controls != of or not of, f"{controls} controls passed"), (sorted(r["n"] for r in rows) != list(range(COUNT)), "not every variant once"),
        (not all(r["ok"] and r["verdict"] == ("caught" if r["n"] else "survived") for r in rows), "not every variant as expected")) if bad]
    for r in sorted(rows, key=lambda r: r["n"]): print(f"{r['n']:2} {r['verdict']:8} {r['group']:8} {r['title']}: {r['why'][:160]}")
    print("FAILED  " + ", ".join(problems) if problems else f"{COUNT - 1} caught, the unchanged source passed, {of} shards on one set of files")
    return bool(problems)


if __name__ == "__main__": sys.exit(total(*sys.argv[2:]) if sys.argv[1] == "sum" else shard(*map(int, sys.argv[1:])))
