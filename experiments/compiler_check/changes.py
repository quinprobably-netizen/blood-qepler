#!/usr/bin/env python3
"""Break one line at a time in the staged tree. The named test has to notice it, for the expected reason.

  changes.py control          both packages unchanged: all 110 and all 11 tests pass
  changes.py SHARD SHARDS     every SHARDSth change of changes.tsv, from number SHARD on

changes.tsv: number, package, file, first byte, next byte, replacement in base64 or -, sha256 of the changed
file, test, reason. A change counts only if every chosen test ran to its end and the named one failed with that
reason: `assertion`, `error` (a refusal that the test passes on), or a trap with the function it was in.
MODE= gives development builds, which the last line shows.
"""
import base64, hashlib, os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODE = os.environ.get("MODE", "--release")
COUNT = {"compiler": 110, "path": 11}
VERDICT = re.compile(r"^(?:ok )?listed=0 picked=(\d+) executed=(\d+) passed=(\d+) failed=(\d+) skipped=0 refused=0$", re.M)


def reason(text):
    if re.match(r"(trap: assertion_failed in |failure: assert failed in )", text): return "assertion"
    if re.match(r"failure: test \S.* returned error .*propagated by '\?' or 'fail'", text): return "error"
    m = re.match(r"trap: (\w+) in \w+:(\S+) at ", text)
    return f"{m[1]} {m[2]}" if m else "unknown"


def trial(package, test=None, change=None):
    """Whether the run finished, its counts, and by test what the log says about each failure."""
    work = Path(tempfile.mkdtemp(prefix="change."))
    try:
        if package == "path":
            shutil.copytree(ROOT / "experiments", work / "experiments")
            for f in (work / "experiments/compiler").glob("*_tests.blood"): f.unlink()
            (work / "workspace.blood").write_text('Workspace { members: ["experiments/compiler", "experiments/q8", "experiments/q8compile"] }\n')
            top = work
        else:
            top = work / "experiments/compiler"
            shutil.copytree(ROOT / "experiments/compiler", top)
        if change:
            file, first, after, insert, want = change
            data = (work / file).read_bytes()
            data = data[:first] + insert + data[after:]
            if hashlib.sha256(data).hexdigest() != want: sys.exit(f"{file}: not the change that was listed")
            (work / file).write_bytes(data)
        command = ["blood", "test", "--engine", "native", *MODE.split(), "--timeout", "100" if test else "300", *(["-k", test] if test else [])]
        try: p = subprocess.run(command, cwd=top, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=200 if test else 500)
        except subprocess.TimeoutExpired: return False, None, {}, "ran out of time"
        counts = VERDICT.findall(p.stdout)
        failures, name = {}, None
        for line in p.stdout.splitlines():
            if m := re.match(r"(\S.*) \(depth \d+, \w+\)", line): name = m[1]
            if m := re.match(r"  fail cases=\d+: blood (.*)", line): failures.setdefault(name, []).append(m[1])
        n = tuple(map(int, counts[0])) if len(counts) == 1 else None
        done = n is not None and 0 < n[0] == n[1] == n[2] + n[3] and len(failures) == n[3] and p.returncode == (n[3] > 0)
        return done, n, failures, p.stdout
    finally: shutil.rmtree(work)


def table():
    rows = [line.split("\t") for line in (ROOT / "changes.tsv").read_text().splitlines()]
    if [int(r[0]) for r in rows] != list(range(len(rows))): sys.exit("changes.tsv is not in order")
    return rows


def main():
    if sys.argv[1:] == ["control"]:
        good = 0
        for package, count in COUNT.items():
            done, n, _, out = trial(package)
            ok = done and n == (count, count, count, 0)
            good += ok
            print("PASSED" if ok else "WRONG", package, n, flush=True)
            if not ok: print(out)
        print(f"control: {good}/2 packages, mode={MODE or 'dev'}")
        sys.exit(good != 2)
    shard, shards = map(int, sys.argv[1:])
    rows, good = table()[shard::shards], 0
    for number, package, file, first, after, insert, want, test, expected in rows:
        change = (file, int(first), int(after), b"" if insert == "-" else base64.b64decode(insert), want)
        done, n, failures, out = trial(package, test, change)
        found = failures.get(test, [])
        ok = done and bool(found) and all(reason(x) == expected for x in found)
        good += ok
        print("NOTICED" if ok else "AGAINST", number, file, f"{test} | expected {expected} |", " // ".join(found) or "no failure of this test", flush=True)
        if not ok: print(*out.splitlines()[-25:], sep="\n", flush=True)
    print(f"{good}/{len(rows)} changes noticed as expected, mode={MODE or 'dev'}")
    sys.exit(good != len(rows))


if __name__ == "__main__": main()
