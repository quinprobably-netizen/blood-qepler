#!/usr/bin/env python3
"""Take one rule out at a time and see that the drill notices. Started by `pairrun.sh mutants DIR [NAME...]`.

DIR is a finished build. NAME is a mutant, or `parent`, `worker` or `plan` for all of one file. Each mutant is a copy of
this directory with one change, and names the one group of the drill that has to fail because of it. That group has
to pass with the unchanged copy first. A drill that breaks off does not count as noticing. Prints one line of
tab-separated values a mutant: name, group, failed checks, the first of them. Exit status 0 if all were noticed.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARENT, WORKER, PLAN = "parent.py", "blood/worker/worker.blood", "blood/plan/plan.blood"
MUTANTS = {
    # name: (file, group, what is there, what is there instead)
    "one-die-twice": (PARENT, "twins", "self.need(first != second,", "self.need(True,"),
    "go-at-each-ready": (PARENT, "barrier", "            side.ready = line\n", "            side.ready = line\n"
                         "            side.ordered = side.order('GO', self.run)\n"),
    "digest-unread": (PARENT, "protocol", 'self.need(side.ready["digest"] == right,', "self.need(True,"),
    "any-run": (PARENT, "protocol", "if run != self.run:", "if False:"),
    "any-die": (PARENT, "protocol", "if type(die) is not int or die != side.die:", "if False:"),
    "any-lanes": (PARENT, "protocol", 'if (line["from"], line["lanes"]) != (side.half["from"], side.half["lanes"]):', "if False:"),
    "done-before-go": (PARENT, "protocol", "if not side.ordered:\n", "if False:\n"),
    "real-library": (PARENT, "protocol", 'if not line["simulated"]:', "if False:"),
    "line-cut-off": (PARENT, "protocol", 'rest = b""\n            lines.append(b"")', 'lines.append(rest)\n            rest = b""'),
    "any-length": (PARENT, "protocol", 'return [line if len(line) <= MAX_LINE else b"" for line in lines]', "return lines"),
    "exit-status-unread": (PARENT, "protocol", "(side.code or not side.done)", "(not side.done)"),
    "done-is-enough": (PARENT, "protocol", "while not all(side.done and side.gone() for side in self.sides):", "while not all(side.done for side in self.sides):"),
    "unchecked-request": (PARENT, "request", 'self.need(False, "Reference", f"the oracle cannot check this: {error}")', "want = b''"),
    "oracle-unread": (PARENT, "oracle", 'self.need(not verdict["wrong_bits"],', "self.need(True,"),
    "stop-unread": (PARENT, "stop", "for fd, why in self.stop.items() if state(fd))", "for fd, why in ())"),
    "no-last-look": (PARENT, "late", "            last_look()\n", ""),
    "result-replaced": (PARENT, "once", "            os.link(part, name,", "            self.has(name) and os.unlink(name, dir_fd=self.fd)\n            os.link(part, name,"),
    "strays-left": (PARENT, "late", "os.kill(pid, signal.SIGKILL)", "pass"),
    "first-heard-first": (PARENT, "both", 'return sorted(found, key=lambda cause: cause[1]["t"])', "return found"),
    "first-verdict-stays": (PARENT, "both", "verdict, first = (self.causes(step, waiting) or [(halt.verdict, halt.first)])[0]", "verdict, first = halt.verdict, halt.first"),
    "late-counts-as-refused": (PARENT, "order", "if now() >= self.until:  #", "if now() >= self.until and not self.faults:  #"),
    "stop-dated-when-read": (PARENT, "order", "((why, self.lookout.since(fd)) for fd, why", "((why, now()) for fd, why"),
    "exit-dated-when-read": (PARENT, "order", "self.lookout.since(child.ended_fd), child.process.wait()", "now(), child.process.wait()"),
    "nobody-on-the-lookout": (PARENT, "order", "            for fd, _ in self.epoll.poll():\n                self.since(fd)\n", "            for fd, _ in self.epoll.poll():\n                fd == self.bell and self.since(fd)\n"),
    "exit-waits-for-the-pipes": (PARENT, "ready", "if side.code is not None and not side.killed()", "if side.gone() and not side.killed()"),
    "any-time-after-go": (PARENT, "order", "            self.said = at  #", "            pass  #"),
    "go-in-one-breath": (PARENT, "late", "            self.pump(now())\n            for other in self.sides:\n", "            for other in self.sides:\n"),
    "unsent-go-unseen": (PARENT, "ready", 'self.need(side.order("GO", self.run), "Barrier", "gone before GO", side.die, self.lost(side))', 'side.order("GO", self.run)'),
    "only-the-next-die-looked-at": (PARENT, "ready", "why = None if other.ordered else other.unfit()", "why = other.unfit() if other is side else None"),
    "ready-too-soon": (PARENT, "ready", "            if side.hungry():\n", "            if False:\n"),
    "half-a-line-unseen": (PARENT, "ready", " or self.text[out]", ""),
    "last-look-hears-nothing": (PARENT, "ready", " or state(out):", ":"),
    "last-look-forgets-the-request": (PARENT, "ready", "        if self.hungry():\n", "        if False:\n"),
    "death-dated-when-read": (PARENT, "ready", "self.lookout.since(side.ended_fd) if state(side.ended_fd) else now()", "now()"),
    "partial-go-untold": (PARENT, "ready", '("none", "partial", "both")[sum(side.ordered for side in self.sides)]', '"both" if any(side.ordered for side in self.sides) else "none"'),
    "planner-unwatched": (PARENT, "stop", "        while not planner.gone():\n            self.pump(self.until)\n",
                          "        while not planner.gone():\n            self.pump(self.until, watch=False)\n"),
    "next-to-anybody": (PARENT, "apart", "if threads() > 1 or not childless():", "if False:"),
    "next-to-a-child": (PARENT, "apart", "if threads() > 1 or not childless():", "if threads() > 1:"),
    "next-to-a-handler": (PARENT, "apart", "if signal.getsignal(signal.SIGCHLD) is not signal.SIG_DFL:", "if False:"),
    "stop-by-its-own-number": (PARENT, "apart", "stop = None if stop is None else high(stop)", "pass"),
    "no-space-of-its-own": (PARENT, "apart", '"--unshare-pid", "--as-pid-1", ', ""),
    "outlives-its-box": (PARENT, "apart", "    die_with_parent()\n    signal.signal(", "    signal.signal("),
    "caller-does-not-wait": (PARENT, "apart", "process.wait((GRACE + 3 * SLACK) / SECOND)", "pass"),
    "reaper-for-ever": (PARENT, "ends", "held.callback(subreaper, subreaper(True))", "subreaper(True)"),
    "descriptors-left": (PARENT, "ends", "        held.callback(lambda: [child.close() for child in self.crew()])\n", ""),
    "folder-by-its-name": (PARENT, "ends", "os.link(part, name, src_dir_fd=self.fd, dst_dir_fd=self.fd,", "os.link(part, os.path.join(self.path, name), src_dir_fd=self.fd,"),
    "link-forgotten": (PARENT, "ends", "                if self.has(name, fd):\n", "                if False:\n"),
    "listener-decides": (PARENT, "ends", "except (BaseException if self.ending else Exception) as error:", "except ZeroDivisionError as error:"),
    "listener-ends-the-end": (PARENT, "ends", "except (BaseException if self.ending else Exception) as error:", "except Exception as error:"),
    "full-disk-breaks-off": (PARENT, "ends", "except Exception as error:  # a program", "except ZeroDivisionError as error:  # a program"),
    "caller-missed-by-nobody": (PARENT, "apart", 'stop = {heed(): "told to stop", job["alive"]: "the caller is gone"} |', 'stop = {heed(): "told to stop"} |'),
    "last-line-matters": (PARENT, "command", "        with contextlib.suppress(OSError):\n            os.write(stream.fileno(), text.encode())\n", "        os.write(stream.fileno(), text.encode())\n"),
    "opposite-before-the-launch": (PARENT, "copies", "if 1 < n.bit_count() < 7)", "if 1 < n.bit_count())"),
    "result-before-the-end": (PARENT, "strays", "        self.clear()\n", ""),
    "fault-without-trouble": (PARENT, "protocol", "            if not side.troubled:\n", "            if False:\n"),
    "ready-after-trouble": (PARENT, "protocol", 'if side.troubled and kind != "FAULT":', "if False:"),
    "count-unread": (PARENT, "protocol", 'if line["checked"] != 9 * side.half["lanes"] + GUARDS:', "if False:"),
    "address-unread": (PARENT, "protocol", 'if not is_address(line["pci"]):', "if False:"),
    "any-time": (PARENT, "protocol", 'if not side.said <= line["at"] <= now():', "if False:"),
    "last-key-wins": (PARENT, "protocol", "if len(line) != len(pairs):", "if False:"),
    "planner-says-it-twice": (PARENT, "protocol", "object_pairs_hook=once) for raw in planner.answer", ") for raw in planner.answer"),
    "not-hex-breaks-off": (PARENT, "protocol", 'except ValueError:\n            self.need(False, "Join"', 'except ZeroDivisionError:\n            self.need(False, "Join"'),
    "stuck-planner-untold": (PARENT, "late", "for child in self.crew() if not child.gone()]", "for child in self.sides if not child.gone()]"),
    "same-blank-as-ever": (PARENT, "partial", "        self.blank = unlike(want)\n", "        self.blank = bytes.fromhex('a5a5a57f') * (len(want) // 4)\n"),
    "nobody-killed": (PARENT, "both", "signal.pidfd_send_signal(self.ended_fd, signal.SIGKILL)", "pass"),
    "nothing-read-back": (WORKER, "stale", "if output { compare(mut desk)? }", ""),
    "read-back-unread": (WORKER, "partial", "if back != desk.sent[i].bytes {", "if back.len() != desk.sent[i].bytes.len() {"),
    "launch-never-withdrawn": (WORKER, "veto", "m.kernel = .Ended", "m.kernel = .MayRun"),
    "launch-always-withdrawn": (WORKER, "veto", "s = if held { withdraw(move pending) } else { Pending.settle(move pending, try carry_out(mut desk, call)) }",
                                "let launched = call is .Launch { .. }\n                let reply: Result<Reply, DriverError> = if held { .Err(DriverError { code: NOT_CALLED }) } else { try carry_out(mut desk, call) }\n"
                                "                s = if held || launched && reply.is_err() { withdraw(move pending) } else { Pending.settle(move pending, move reply) }"),
    "code-kept-quiet": (WORKER, "fatal", """cause: "Driver $code" })\n    DriverError { code }""", """cause: "Driver $code" })\n    DriverError { code: NOT_CALLED }"""),
    "closed-pipe-ends-it": (WORKER, "solo", "        std.sys.Process.ignore_sigpipe()\n", ""),
    "sleeping-clock": (WORKER, "solo", "priv const CLOCK_BOOTTIME: i32 = 7", "priv const CLOCK_BOOTTIME: i32 = 1"),
    "bytes-left-out": (WORKER, "partial", "if back != again {", "if false {"),
    "old-bytes-unseen": (WORKER, "partial", "if back[GUARD + j] == desk.blank[j] {", "if false {"),
    "second-copy-over-what-was-sent": (WORKER, "copies", "let again = fetch(from, back.view_of())?", "let again = fetch(from, flipped(desk.sent[i].bytes.view_of()).view_of())?"),
    "copy-over-zeros": (WORKER, "partial", "let copy = flipped(like)", "let copy: Vec<u8> = Vec.filled(like.len(), 0u8)"),
    "any-order": (WORKER, "solo", 'if order.kind != "GO" {', 'if order.kind == "" {'),
    "order-of-any-run": (WORKER, "solo", "if order.run != desk.run || order.die", "if order.die"),
    "no-own-deadline": (WORKER, "solo", "if boottime() >= desk.until {", "if desk.until == 0 {"),
    "trouble-told-last": (WORKER, "both", "if s.m.troubles.len() > 0 { tell(mut desk, s.m.troubles[0]) }", "if false { tell(mut desk, s.m.troubles[0]) }"),
    "ordinal-for-pci": (WORKER, "twins", 'desk.pci.push("$part")', 'desk.pci.push("$device")'),
    "halves-swapped": (PLAN, "publish", "out.append_copy(bytes)", "let whole = bytes.clone()\n        whole.append_copy(out)\n        out = move whole"),
    "both-from-zero": (PLAN, "publish", "            total\n            from\n", "            total\n            from: 0\n"),
}


def main(script, build, names):
    kinds = {"parent": PARENT, "worker": WORKER, "plan": PLAN}
    chosen = [m for m in MUTANTS if not names or m in names or any(MUTANTS[m][0] == kinds.get(n) for n in names)]
    if set(names) - set(MUTANTS) - set(kinds):
        print(__doc__, *MUTANTS, sep="\n", file=sys.stderr)
        return 64
    with tempfile.TemporaryDirectory(dir=Path.home() / ".cache/tmp", prefix="k80-pairrun-mutants.") as scratch:
        def copy(name):
            return Path(shutil.copytree(os.environ.get("PAIR", HERE), Path(scratch, name), ignore=shutil.ignore_patterns("*.md")))

        def call(pair, verb, *args):
            return subprocess.run(["/usr/bin/bash", script, verb, *map(str, args)], env={"PATIENCE": "60"} | os.environ | {"PAIR": str(pair)},
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True)

        good = call(copy("unchanged"), "drill", build, *dict.fromkeys(MUTANTS[m][1] for m in chosen))
        if good.returncode:
            print("the unchanged copy fails", good.stdout, good.stderr, sep="\n", file=sys.stderr)
            return 1
        print(f"unchanged\t-\t0\t{good.stdout.splitlines()[-1]}", flush=True)
        missed = 0
        for name in chosen:
            file, group, old, new = MUTANTS[name]
            pair, programs = copy(name), build
            text = (pair / file).read_text()
            if text.count(old) != 1:
                raise SystemExit(f"{name}: its place in {file} is there {text.count(old)} times")
            (pair / file).write_text(text.replace(old, new))
            if file != PARENT:
                part = "worker" if file == WORKER else "plan"
                made = call(pair, "build", Path(scratch, f"{name}-build"), part)
                if made.returncode:
                    raise SystemExit(f"{name}: does not build\n{made.stdout}{made.stderr}")
                programs = Path(shutil.copytree(build, Path(scratch, f"{name}-programs")))
                shutil.copy2(Path(scratch, f"{name}-build", part), programs / part)
            done = call(pair, "drill", programs, group)
            failures = [line for line in done.stdout.splitlines() if line.startswith(f"FAIL {group}: ")]
            noticed = done.returncode == 1 and failures and "Traceback" not in done.stderr
            missed += not noticed
            says = failures[0][len(f"FAIL {group}: "):] if noticed else f"NOT NOTICED, status {done.returncode} {(done.stderr or done.stdout).strip()[-300:]!r}"
            print(f"{name}\t{group}\t{len(failures)}\t{says[:160]}", flush=True)
    print(f"{len(chosen) - missed} of {len(chosen)} mutants noticed")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], Path(sys.argv[2]), sys.argv[3:]))
