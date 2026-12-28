#!/usr/bin/env python3
"""Break one rule at a time and see that the named group of judge.py notices. Each variant is built from nothing by test.sh.

  mutants.py DIR             all of them. DIR has to be new and below ~/.cache/tmp
  mutants.py DIR 3 7 12      only these
  mutants.py --list          only see that every edit still fits the source
A variant that does not compile, that the named group lets through or that fails for another reason, counts as a failure here.
"""
import os, re, shutil, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
R, F, C, N, W, X = "bind/run.blood", "bind/fault.blood", "bind/claims.blood", "bind/canonical.blood", "worker/main.blood", "fake/exchange.h"
# The launch contract is another package. binary.py and steps.sh are the checks themselves.
S, B, T = "../swap/launch/session.blood", "binary.py", "steps.sh"
WORDED = (R, F, C, S, B, T)
LAUNCHED = "    if code != 0 { fail blame(.Launch, status(code)) }\n"
LATCH = "    if cuda.quarantined() { fail refused(step, LATCHED) }\n"
PUBLISH = "    if troubles.len() == 0 { go(.Publish) catch { trouble => note(mut troubles, trouble) } }\n"
PLACES = "step is .Write(_) | .Wait | .Read(_) | .Verify"
OTHERWISE, STOPPED = "        _ => false\n", ".Stopped => leaves_copies_unchecked(t.step)"
KEEP = 'if cuda.quarantined() { LATCHED } else if h.kernel != .Ended { "the device may still be using it" } else { "" }'

# What breaks, the group that has to notice, then (file, old, new). The first is the control and has to pass. WHY below has
# what the group has to say, for every one in WORDED.
ALL = [
    ("nothing", "faults", (R, "", "")),
    # The order of things
    ("input and output exchanged", "good", (R, "call.cells[0], call.cells[1]", "call.cells[1], call.cells[0]")),
    ("a read before the wait", "good", (R, LAUNCHED, LAUNCHED + "    let _ = h.read(.Read(.Output), .Output, job.wanted.view_of())?\n")),
    ("released oldest first", "good", (R, "(try h.blocks.pop()).ok()", "(try h.blocks.swap_remove(0)).ok()")),
    ("no wait after a failed launch", "faults", (R, "if h.kernel == .MayRun && !cuda.quarantined() {", "if false {")),
    ("released after a wait that failed", "faults", (R, KEEP, 'if cuda.quarantined() { LATCHED } else { "" }')),
    ("one address freed twice", "places", (R, "if !known {", "if known || !known {")),
    # What may be published
    ("a negative status is a success", "faults", (R, LAUNCHED, LAUNCHED.replace("!=", ">"))),
    ("nobody asks whether to stop", "faults", (R, "if Caller.wants_stop() {", "if Caller.wants_stop() && step == .Init {")),
    ("published although a release failed", "faults", (R, "if troubles.len() == 0 { return result }", "if troubles.len() == 0 || result.len() > 0 { return result }")),
    ("a failed release goes unsaid", "pairs", (R, "if done is .Err(cuda.Refused { code }) { note(mut troubles, blame(step, code)) }", "if done is .Err(cuda.Refused { .. }) {}")),
    ("no look at what arrived", "copies", (R, 'if h.read(.Write(role), role, frame)? != frame { fail contradiction(.Write(role), "the copy did not arrive") }', "let _ = h.read(.Write(role), role, frame)?")),
    ("the host's copy starts out right", "copies", (R, "let copy = flipped(like)", "let copy = like.to_vec()")),
    ("the output is not compared", "copies", (R, "if got != job.wanted {", "if got.len() != job.wanted.len() {")),
    ("the input is not looked at again", "copies", (R, "if sent != job.sent {", "if sent.len() != job.sent.len() {")),
    ("a stop during the releases goes unseen", "stops", (R, PUBLISH, "    if troubles.len() == 0 && cuda.quarantined() { note(mut troubles, refused(.Publish, LATCHED)) }\n")),
    ("a latch during the releases goes unseen", "latched", (R, PUBLISH, "    if troubles.len() == 0 && Caller.wants_stop() { note(mut troubles, Trouble { step: .Publish, cause: .Stopped }) }\n")),
    # Sizes
    ("the canonical exchange takes any length", "sizes", (N, "blocks: CANONICAL_BLOCKS,", "blocks: input.len() / BLOCK_BYTES,")),
    ("the length decides", "sizes", (R, "if r.input.len() != expected {", "if r.input.len() % BLOCK_BYTES != 0 {")),
    ("more than a die holds", "sizes", (C, "u64 = 6 << 30", "u64 = 16 << 30")),
    ("the worker waits for the end of the input", "requests", (W, "read_all_bytes(expected)?", "read_all_bytes(expected + 4096)?")),
    ("an image of another length is judged by its content", "requests", (W, "    if image.len() != swapbind.SWAP_IMAGE_BYTES { fail std.NotFound {} }\n", "")),
    # What a driver says
    ("a grid that is too small", "answers", (C, "if blocks > v.grid_x.to_u64() {", "if false {")),
    ("no upper limit for a die", "answers", (C, "if claimed > most {", "if false {")),
    ("a block wider than its threads", "answers", (C, "if v.block_x > v.threads_per_block {", "if false {")),
    ("too few registers for a block", "answers", (C, "if d.registers < demand(KERNEL_THREADS, KERNEL_REGISTERS) {", "if false {")),
    ("the registers of a whole multiprocessor", "answers", (C, "d.registers, BLOCK_REGISTERS.to_i32())", "d.registers, 131072)")),
    ("nobody asks about the 64 lanes", "answers", (C, "in [KERNEL_THREADS, threads] {", "in [threads] {")),
    ("nobody asks about the function's own limit", "answers", (C, "in [KERNEL_THREADS, threads] {", "in [KERNEL_THREADS] {")),
    ("just enough registers are too few", "answers", (C, "if wanted > d.registers {", "if wanted >= d.registers {")),
    ("a function with more threads than the die", "answers", (C, "if threads > d.device.threads_per_block {", "if false {")),
    ("any register count", "answers", (C, "if registers < KERNEL_REGISTERS || registers > MOST_THREAD_REGISTERS {", "if false {")),
    ("any shared size", "answers", (R, "property(function, FUNCTION_SHARED_SIZE_BYTES)?", "property(function, FUNCTION_SHARED_SIZE_BYTES)? * 0 + 256")),
    ("the contract's own alignment", "places", (R, "if address % ALIGNMENT != 0 {", "if address % 4 != 0 {")),
    ("any partner", "images", (R, "if image.mask != r.mask {", "if image.mask > 63 {")),
    ("a library that says it is not the fake", "requests", (R, "if Api.fake_driver() != 1 {", "if Api.fake_driver() > 1 {")),
    # What outlives a request
    ("a contradiction is forgiven", "copies", (F, ".Contradiction(_) | .Kept(_) => true", ".Contradiction(_) => false\n        .Kept(_) => true")),
    ("v2's list of statuses, at every step", "table", (F, OTHERWISE, "        _ => code is 1 | 2 | 100 | 101 | 500 | 701\n")),
    ("no device, long after there was one", "table", (F, OTHERWISE, "        _ => code == 100\n")),
    ("an invalid value for the launch", "table", (F, OTHERWISE, "        .Launch => code == 1\n" + OTHERWISE)),
    ("701 from a copy back", "table", (F, OTHERWISE, "        .Read(_) => code == 701\n" + OTHERWISE)),
    ("701 from the launch", "table", (F, OTHERWISE, "        .Launch => code == 701\n" + OTHERWISE)),
    ("no such device ends the process", "table", (F, ".Init | .Device => code is 100 | 101", ".Init | .Device => code == 100")),
    ("every stop is forgiven", "stops", (F, STOPPED, ".Stopped => false")),
    ("every stop ends the process", "stops", (F, STOPPED, ".Stopped => true")),
    ("a stop before the first look is forgiven", "stops", (F, PLACES, PLACES.replace(".Write(_) | ", ""))),
    ("a stop before the wait is forgiven", "stops", (F, PLACES, PLACES.replace(".Wait | ", ""))),
    ("a stop before a copy back is forgiven", "stops", (F, PLACES, PLACES.replace(".Read(_) | ", ""))),
    ("a stop before the comparison is forgiven", "stops", (F, PLACES, PLACES.replace(" | .Verify", ""))),
    ("a fault does not latch", "stale", (R, "    if quarantined { cuda.quarantine() }\n", "")),
    ("a stop that ends the process does not latch it", "stops", (R, "    if quarantined { cuda.quarantine() }\n", "    if quarantined && !(troubles[0].cause is .Stopped) { cuda.quarantine() }\n")),
    ("a latch from outside waits for the next request", "latched", (R, LATCH, "")),
    ("released after a latch from outside", "latched", (R, KEEP, KEEP.replace("if cuda.quarantined() { LATCHED } else ", ""))),
    ("a fault in cleanup is told too late", "endings", (R, "if troubles.len() == 0 { Caller.failing(t) }", "if troubles.len() == 0 && !(t.step is .Free(_)) { Caller.failing(t) }")),
    # Which buffer a handle means
    ("each session numbers its own buffers", "stale", (S, "    let b = Buffer { die: s.device.die, context: s.context, base, bytes, serial: std.sync.next_unique_id() }\n",
        "    s.device.grid_x -= 1\n    let b = Buffer { die: s.device.die, context: s.context, base, bytes, serial: s.device.grid_x.to_u64() }\n")),
    ("one number for all buffers of a session", "stale", (S, "serial: std.sync.next_unique_id()", "serial: s.module")),
    ("a release goes by the address", "stale", (S, "find_index({ o => o == b })", "find_index({ o => o.base == b.base })")),
    # The checks of the build
    ("the emitter runs unseen", "binaries", (T, 'looked_at emitter/emit "/lib64/ld-linux-x86-64.so.2 libc.so.6" alone emitter/emit\n', "")),
    ("the emitter may ask for a driver", "binaries", (B, 'need(kinds["driver"] == want,', 'need(not want or kinds["driver"] == want,')),
    ("a library is asked for nothing", "binaries", (B, 'def library(path, *want):\n    need(want, f"{path}: no driver names to look for")\n', "def library(path, *want):\n")),
    ("a missing function passes", "binaries", (B, """    need(set(expected) <= set(found), f"{place} lacks {sorted(set(expected) - set(found))}")\n""", "")),
    ("no function is asked for", "binaries", (B, '    need(expected, f"{place}: no C functions to look for")\n', "")),
    ("the C files at another level than the build's", "signatures", (T, '"\\${options[@]}" -S -emit-llvm', '"\\${options[@]}" -O1 -S -emit-llvm')),
    ("any level will do", "signatures", (B, 'need(marks == {wanted == "O0"},', "need(marks,")),
    # The fake library
    ("stored before every lane has passed", "damage", (X, "                else v = get(lane, to, &bad), target[lane] = host;", "                else v = get(lane, to, &bad), target[lane] = host, memcpy(host, &v, 4);")),
    ("half of the parameters", "damage", (X, "if (seen != 3 || exchange.places[0] == exchange.places[1] || !exchange.shared) exchange.words = 0;", "if (!exchange.shared) exchange.words = 0;")),
]

# What the group says about it, as a regular expression from the start of its message. Another failure is not this one.
GOOD_ANYWAY = r".*a status that nobody forgives there, and the process counts as good"
WHY = {
    "input and output exchanged": r"\[good request\] log line \d+: got \['cuLaunchKernel ",
    "a read before the wait": r"\[good request\] the launch is not followed by a synchronize",
    "released oldest first": r"\[good request\] (releases out of order|log line \d+: got \['cuMemFree_v2 )",
    "no wait after a failed launch": r"\[24 refuse 1\] the launch is not followed by a synchronize",
    "released after a wait that failed": r"\[24 stick 1\] calls after a synchronize that failed",
    "one address freed twice": r"\[\{2: 0\}\] something was released twice",
    "a negative status is a success": r"\[24 refuse -5\] log line \d+: got \['cuMemcpyDtoH_v2 ",
    "nobody asks whether to stop": r"\[1 stop 0\] log line \d+: got \['cuDeviceGet ",
    "published although a release failed": r"\[28 refuse 1\] published although a call failed",
    "a failed release goes unsaid": r"\[11 stop 0;12 refuse 2\] something is left, and the process counts as good",
    "no look at what arrived": r"\[20 short 0\] log line \d+: got \['cuMemcpyDtoH_v2 ",
    "the host's copy starts out right": r"\[22 short 0\] log line \d+: got \['cuMemcpyDtoH_v2 ",
    "the output is not compared": r"\[27 short 0\] published a wrong result",
    "the input is not looked at again": r"\[26 short 0\] stderr line 0: got \[\]",
    "a stop during the releases goes unseen": r"stop in call 28: \['result ",
    "a latch during the releases goes unseen": r"latched in call 31: \['result ",
    "the length decides": r"1: Trouble .*the contract wants another size",
    "more than a die holds": r"25165823: Trouble .*expected 6442450688 bytes of input",
    "a grid that is too small": r"\[\{5: 1\}\] log line \d+: got \['cuCtxCreate_v2 ",
    "no upper limit for a die": r"\[\{1: 1025\}\] log line \d+: got \['cuCtxCreate_v2 ",
    "a block wider than its threads": r"\[\{1: 63\}\] stderr line 0: got .*Cause.Refused .*no blocks of 64 lanes",
    "too few registers for a block": r"\[\{12: 2047\}\] log line \d+: got \['cuCtxCreate_v2 ",
    "the registers of a whole multiprocessor": r"\[\{12: 65537\}\] log line \d+: got \['cuCtxCreate_v2 ",
    "nobody asks about the 64 lanes": r"\[\{12: 3071\} \{0: 128, 4: 17\}\] stderr line 0: got .*128 threads with 17 registers",
    "nobody asks about the function's own limit": r"\[\{12: 2048\} \{0: 129, 4: 12\}\] log line \d+: got \['cuMemAlloc_v2 ",
    "just enough registers are too few": r"\[\{12: 2048\} \{0: 129, 4: 12\}\] stderr line 0: got .*64 threads with 12 registers occupy 2048, more than the 2048 of a block",
    "a function with more threads than the die": r"\[\{0: 1025\}\] log line \d+: got \['cuMemAlloc_v2 ",
    "any register count": r"\[\{4: 0\}\] log line \d+: got \['cuMemAlloc_v2 ",
    "any shared size": r"\[\{1: 0\}\] log line \d+: got \['cuMemAlloc_v2 ",
    "the contract's own alignment": r"\[\{1: 4\}\] log line \d+: got \['cuMemAlloc_v2 ",
    "any partner": r"shuffle partner is lane xor 2: .*Step.Verify, cause: Cause.Contradiction .*the output is not the exchange",
    "a library that says it is not the fake": r"a library that says no: -6 ",
    "a contradiction is forgiven": r"\[20 short 0\] stderr line 1: got .*Cause.Contradiction .*quarantined=false",
    "v2's list of statuses, at every step": r"\[3 refuse 1\]" + GOOD_ANYWAY,
    "no device, long after there was one": r"\[3 refuse 100\]" + GOOD_ANYWAY,
    "an invalid value for the launch": r"\[24 refuse 1\]" + GOOD_ANYWAY,
    "701 from the launch": r"\[24 refuse 701\]" + GOOD_ANYWAY,
    "701 from a copy back": r"\[26 refuse 701\]" + GOOD_ANYWAY,
    "no such device ends the process": r"\[1 refuse 101\] stderr line 1: got .*quarantined=true",
    "every stop is forgiven": r"stop in call 19: \['[^']*quarantined=false",
    "every stop ends the process": r"stop in call 1: \['[^']*quarantined=true",
    "a stop before the first look is forgiven": r"stop in call 19: \['[^']*quarantined=false",
    "a stop before the wait is forgiven": r"stop in call 24: \['[^']*quarantined=false",
    "a stop before a copy back is forgiven": r"stop in call 25: \['[^']*quarantined=false",
    "a stop before the comparison is forgiven": r"stop in call 27: \['[^']*quarantined=false",
    "a fault does not latch": r"1 refuse 1: .*'result ",
    "a stop that ends the process does not latch it": r"stop in call 19, then a second request: \[.*quarantined=true', 'result ",
    "each session numbers its own buffers": r"probe stale: \['buffers of the first session: planned'\]",
    "one number for all buffers of a session": r"probe stale: \['freed output: planned, given up'\]",
    "a release goes by the address": r"probe stale: \['freed output: not a live buffer of this context, given up'\]",
    "the emitter runs unseen": r"emitter/emit ran, and binary.py has not seen it",
    "the emitter may ask for a driver": r"binary.py alone, expected .*differ by .*: 0 ?$",
    "a library is asked for nothing": r"binary.py library, expected 'no driver names to look for': 0 ?$",
    "a missing function passes": r"binary.py abi, expected .*lacks .*: 0 ?$",
    "no function is asked for": r"binary.py abi, expected 'no C functions to look for': 0 ?$",
    "the C files at another level than the build's": r"binary.py level, expected 'a pass': 1 FAILED  .*-launch.ll was not compiled at -O0, and the build takes -O0",
    "any level will do": r"binary.py level, expected 'and the build takes': 0 ?$",
    "a latch from outside waits for the next request": r"latched in call 1: \[.*'exit calls=27 .*the model has .*'exit calls=1 ",
    "released after a latch from outside": r"latched in call 11: .*'cuCtxDestroy_v2 ",
    "a fault in cleanup is told too late": r"hang after a fault: ?$",
}
assert all((title in WHY) == (name in WORDED and bool(old)) for title, _, (name, old, _) in ALL)


def main():
    words = sys.argv[1:]
    for title, _, (name, old, _) in ALL:
        count = (HERE / name).read_text().count(old) if old else 1
        if count != 1: sys.exit(f"{title}: {count} places in {name}")
    if words == ["--list"]: return print(*(f"{i:2} {title}" for i, (title, *_) in enumerate(ALL)), sep="\n")
    home = Path(words[0]).resolve()
    home.mkdir()
    bad = 0
    for number in [int(w) for w in words[1:]] or range(len(ALL)):
        title, group, (name, old, new) = ALL[number]
        own = home / f"{number}-own"
        shutil.copytree(HERE, own, ignore=shutil.ignore_patterns("__pycache__"))
        # A file of another package goes to tree.sh by its name in the workspace.
        other = home / f"{number}-borrowed" / os.path.normpath(f"experiments/swapbind/{name}")
        edited = other if name.startswith("../") else own / name
        edited.parent.mkdir(parents=True, exist_ok=True)
        if old: edited.write_text((HERE / name).read_text().replace(old, new))
        done = subprocess.run([HERE / "test.sh", home / str(number), "--judge", group], env={**os.environ, "SRC": str(own), "BORROWED": str(home / f"{number}-borrowed")}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        said = next((line for line in done.stdout.splitlines() if line.startswith((f"FAILED  {group}:", f"ok      {group}:"))), "")
        ok = bool(said) and (done.returncode == 0 if not old else done.returncode == 1 and bool(re.match(rf"FAILED  {group}: " + WHY.get(title, ""), said)))
        print(f"{'ok ' if ok else 'BAD'} {number:2} {title}: {said[:230] or done.stdout[-1500:]}", flush=True)
        bad += not ok
        for made in (own, home / str(number), home / f"{number}-borrowed"): shutil.rmtree(made, ignore_errors=made.name.endswith("borrowed"))
    home.rmdir()
    return bad != 0


if __name__ == "__main__": sys.exit(main())
