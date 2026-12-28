#!/usr/bin/python3 -IBS
"""Stands where the coordinator expects q8worker, with q8worker's four arguments, and starts the real one.

STAND_IN is a JSON list with a plan for each die: {"env": {...}, "does": ["WHAT", ...]}. With nothing to do this process
becomes the real worker, BUILD/worker, which then has only `env` and a log of its driver calls, TRACE/dieN. Otherwise it stays between
the two, passes everything on and does what the plan says. The points at which it can do something, in order:

    first     it has read nothing          middle    it has read half of the input
    read      it has read all of it        staged    READY is built, and hasn't been said yet
    ready     READY is said
    go        GO has come, and hasn't been passed on
    done      the real worker is over, and nothing is said yet
    half      half of the result is said   last      all of it is said
"""
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time

# A stand-in can inherit the preload too. Its own read of the real worker's
# READY must never acknowledge the coordinator's read.
if " mark " in os.environ.get("TRIP", ""):
    del os.environ["TRIP"]
die, count, first, fours = map(int, sys.argv[1:])
plan = json.loads(os.environ["STAND_IN"])[die]
trace = os.environ["TRACE"]
WORKER = os.environ["BUILD"] + "/worker"
system = os.environ.get("LD_LIBRARY_PATH")  # where this machine has its libc
env = {"LD_LIBRARY_PATH": os.environ["BUILD"] + "/fake" + (f":{system}" if system else ""), "FAKE_CUDA_LOG": f"{trace}/die{die}", **plan.get("env", {})}
does = [what.split(" ", 2) for what in plan.get("does", [])]
if not does:
    os.execve(WORKER, [WORKER, *sys.argv[1:]], env)


def stamp(what):
    with open(f"{trace}/times{die}", "a") as f:
        f.write(f"{time.clock_gettime_ns(time.CLOCK_BOOTTIME)} {what}\n")


def helper(kind):
    """Something that is left behind, and says all the time that it is still there. It holds the pipes, or only stays in the
    process group, or not even that, or it holds the pipes from a session of its own."""
    if os.fork():
        return
    if kind in ("closes", "escapes"):
        for fd in (0, 1, 2):
            os.close(fd)
    if kind in ("escapes", "away"):
        os.setsid()
    with open(f"{trace}/beats{die}", "a", buffering=1) as beats:
        for _ in range(6000):
            beats.write(f"{time.clock_gettime_ns(time.CLOCK_BOOTTIME)}\n")
            time.sleep(0.01)
    os._exit(0)


def end_real():
    """What happens to this process happens to a worker, and one that is dead says nothing any more."""
    if real:
        real.kill()
        real.wait()


def at(point):
    for what, where, *arg in does:
        if where != point:
            continue
        stamp(f"{what} {point}")
        if what == "waits":
            time.sleep(float(arg[0]))
        elif what in ("after", "mark"):
            # A required handshake cannot be replaced by a delay or by stdin becoming readable.
            peer, end = f"{trace}/times{1 - die}", time.monotonic() + 3
            while time.monotonic() < end:
                if what == "mark":
                    if os.path.exists(f"{trace}/mark{arg[0]}"):
                        break
                else:
                    try:
                        with open(peer) as f:
                            if any(line.partition(" ")[2] == arg[0] + "\n" for line in f):
                                break
                    except FileNotFoundError:
                        pass
                time.sleep(0.001)
            else:
                end_real()
                raise SystemExit(f"missing {what} {arg[0]}")
        elif what == "hangs":
            while True:
                signal.pause()
        elif what == "stops":  # like a process that the kernel doesn't run
            os.kill(os.getpid(), signal.SIGSTOP)
        elif what == "dies":
            end_real()
            os.kill(os.getpid(), signal.SIGKILL)
        elif what == "leaves":
            end_real()
            os._exit(int(arg[0]))
        elif what == "says":
            say(arg[0].encode().decode("unicode_escape").encode("latin-1"))
            stamp("said")
        elif what == "shows":  # what this process has got from the coordinator
            for fd in os.listdir("/proc/self/fd"):
                try:
                    stamp(f"has {fd} {os.readlink(f'/proc/self/fd/{fd}')}")
                except FileNotFoundError:  # the listing's own
                    pass
        elif what == "warns":
            os.write(2, arg[0].encode() + b"\n")
            stamp("warned")
        elif what == "deaf":
            os.close(0)
            stamp("deafed")
        elif what == "mute":
            os.close(1)
            stamp("muted")
        elif what == "floods":  # stdout, or the descriptor that is named
            fd, flood = int(arg[0]) if arg else 1, memoryview(bytes(80 << 20))  # more than the coordinator may ever hold, and not all the memory there is
            while flood:
                flood = flood[os.write(fd, flood):]
            stamp("is flooded")
            gone = select.poll()
            gone.register(fd, 0)
            gone.poll()  # until nobody can read any more
            os._exit(1)
        elif what == "left":
            helper(arg[0])
        else:
            raise SystemExit(f"{what}?")


def say(data):
    while data:
        data = data[os.write(1, data):]


def take(n):
    data = b""
    while len(data) < n and (part := os.read(0, min(n - len(data), piece))):
        data += part
        if piece < 65536:
            time.sleep(0.0002)
    return data


real = None
changes = {" ".join(what) for what in does}
piece = 512 if "slow input" in changes else 65536
size = {2: 212992, 8: 108160}[count]
at("first")
whole = take(size // 2)
at("middle")
whole += take(size - len(whole))
at("read")
if "flip input" in changes:  # the lowest bit of a number of this half, and still a finite one
    whole = bytearray(whole)
    whole[16 * first] ^= 1
    whole = bytes(whole)
if "flip all" in changes:  # the same on both dies
    whole = bytes([whole[0] ^ 1]) + whole[1:]
if "short input" in changes:
    whole = whole[:-1]
real = subprocess.Popen([WORKER, *sys.argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
try:
    real.stdin.write(whole)
    real.stdin.flush()
    if len(whole) + ("short input" in changes) < size:  # called off
        real.stdin.close()
except BrokenPipeError:
    pass
line = real.stdout.readline()
if line:
    ready = json.loads(line)
    spell = lambda **new: json.dumps(ready | new, separators=(",", ":")).encode() + b"\n"  # noqa: E731
    for what, where, *arg in does:
        if (what, where) == ("ready", "with"):  # other facts in the right spelling
            line = spell(**json.loads(arg[0]))
        elif (what, where) == ("ready", "as"):
            line = {"spaced": json.dumps(ready).encode() + b"\n", "crlf": line[:-1] + b"\r\n", "twice": line * 2, "cut": line[:-2],
                    "unended": line[:-1], "padded": line[:-1] + b" " * 600 + b"\n", "extra": spell(run=1), "less": line.replace(b'"device":0,', b""),
                    "again": line.replace(b'{"domain":0,', b'{"domain":0,"domain":0,'), "text": line.replace(b'"count":', b'"count":0'),
                    "string": line.replace(b'"device":0', b'"device":"0"'), "bytes": b"\xff\xfe" + line, "blank": b"\n" + line,
                    "endless": b"x" * 100000, "order": json.dumps(dict(reversed(ready.items())), separators=(",", ":")).encode() + b"\n",
                    "negative": spell(bus=-1), "large": spell(device=32), "none": b""}[arg[0]]
    stamp("staged")
    at("staged")
    say(line)
    stamp("sent READY")
at("ready")
go = b""
while not {"deaf read", "deaf ready"} & changes and not go.endswith(b"\n") and (part := os.read(0, 4096)):
    go += part
if go:
    at("go")
if "flip go" in changes:
    go = go.replace(b'"count":', b'"Count":')
try:
    if not real.stdin.closed:
        real.stdin.write(go)
        real.stdin.close()
except BrokenPipeError:
    pass
answer = real.stdout.read()
status = real.wait()
at("done")
if answer:
    head, result = answer.split(b"\n", 1)
    name = lambda r: b'{"bytes":%d,"sha256":"%s"}\n' % (len(r), hashlib.sha256(r).hexdigest().encode())  # noqa: E731
    for what, where, *arg in does:
        if (what, where) == ("result", "as"):
            flipped = bytes([result[0] ^ 1]) + result[1:]
            turned = result[len(result) // 2:] + result[:len(result) // 2]
            answer = {"flipped": head + b"\n" + flipped, "rehashed": name(flipped) + flipped, "turned": name(turned) + turned,
                      "last": name(result) + result[:-1] + bytes([result[-1] ^ 128]), "last rehashed": (lambda r: name(r) + r)(result[:-1] + bytes([result[-1] ^ 128])),
                      "zeros": name(bytes(len(result))) + bytes(len(result)), "nan": (lambda r: name(r) + r)(b"\0\0\xc0\x7f" + result[4:]),
                      "short": answer[:-1], "shorter": name(result[:-16]) + result[:-16], "longer": name(result + bytes(16)) + result + bytes(16),
                      "trailed": answer + b"\n", "much": answer + bytes(300000), "headless": result, "heading": head.upper() + b"\n" + result,
                      "none": b"", "twice": answer * 2}[arg[0]]
    if any(what in ("dies", "hangs", "stops", "leaves", "waits") and where == "half" for what, where, *_ in does):
        say(answer[:len(answer) // 2])
        at("half")
        answer = answer[len(answer) // 2:]
    try:
        say(answer)
    except OSError:  # nobody reads it any more, or this process can't say it
        sys.exit(1)
at("last")
for what, where, *arg in does:
    if (what, where) == ("ends", "with"):
        status = int(arg[0])
os._exit(status if status >= 0 else 128 - status)
