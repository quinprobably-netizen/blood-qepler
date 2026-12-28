"""A worker that is not one. It speaks the protocol of wire.blood and breaks one rule of it, for the drill.

    impostor.py MODE

With `honest` it breaks none. Its results are right in every mode but `wrong`, so nothing else can be the reason why
the parent turns it away. It has no driver, not even the fake one.
"""
import hashlib
import json
import os
import signal
import struct
import sys
import time

sys.path.insert(0, "/lab/frozen/validation")
from pointwise import expected  # noqa: E402

mode = sys.argv[1]


def say(kind, end="\n", **facts):
    line = {"kind": kind, "run": run, "die": half["die"], **facts}
    os.write(1, (json.dumps({key: value for key, value in line.items() if value is not None}) + end).encode())


def now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


first = json.loads(sys.stdin.readline())
run, half = first["run"], first["half"]
q, x = bytes.fromhex(half["q"]), bytes.fromhex(half["x"])
out = expected(half["entry"], q, struct.unpack("<f", struct.pack("<I", half["scale"]))[0], x)
blank = bytes.fromhex(first["blank"])
ready = {"pci": f"9:{half['die']}:0", "digest": hashlib.sha256(q + x + blank).hexdigest(), "checked": 9 * half["lanes"] + 6 * 256, "simulated": True, "at": now()}
done = {"from": half["from"], "lanes": half["lanes"], "out": out.hex()}
trouble = {"step": "Step.Launch", "cause": "made up"}
old = "0123456789abcdef" * 2

if mode == "silent":
    sys.exit(0)
if mode == "garbage":
    os.write(1, b"\xff{}[\n")
if mode == "flood":
    try:
        while True:
            os.write(1, b"x" * 65536)
    except BrokenPipeError:
        sys.exit(1)
if mode == "early":  # a result nobody has asked for yet
    say("DONE", **done, at=now())
if mode in ("tells late", "tells after the deadline"):
    at = now()
    time.sleep(0.25 if mode == "tells late" else max(0, first["until"] - at) / 1e9 + 0.05)
    say("TROUBLE", step="Step.Context", cause="Driver 802", at=at)
    say("FAULT", cleanup=[], quarantined=False, at=now())
    sys.exit(3)
if mode in ("fault first", "no word but fault"):
    say("FAULT", cleanup=["made up"], quarantined=True, at=now())
if mode in ("ready after trouble", "cleanup of numbers"):
    say("TROUBLE", **trouble, at=now())
if mode in ("no word but fault", "cleanup of numbers"):
    if mode == "cleanup of numbers":
        say("FAULT", cleanup=[1], quarantined=False, at=now())
    sys.exit(3)
if mode in ("fault first", "ready after trouble"):
    ready["at"] = now()
if mode == "deaf":
    os.close(0)
if mode == "a byte left":  # back into the pipe, as if it had never been read
    os.write(os.open("/proc/self/fd/0", os.O_WRONLY), b" ")
if mode in ("ends, held", "ready, ends, held", "done, killed, held") and os.fork() == 0:  # somebody who keeps the output open
    os.close(0)
    time.sleep(60)
    os._exit(0)
if mode == "ends, held":
    sys.exit(3)
if mode == "old ready":
    say("READY", **ready | {"run": old})
elif mode == "other digest":
    say("READY", **ready | {"digest": hashlib.sha256(x + q + blank).hexdigest()})
elif mode == "old memory":  # the inputs are there, but the output is not what the parent chose
    say("READY", **ready | {"digest": hashlib.sha256(q + x + out).hexdigest()})
elif mode in ("nothing checked", "one byte less"):
    say("READY", **ready | {"checked": 0 if mode == "nothing checked" else ready["checked"] - 1})
elif mode in ("no address", "other spelling", "bus 256"):
    say("READY", **ready | {"pci": {"no address": "", "other spelling": f"9:0{half['die']}:0", "bus 256": "9:256:0"}[mode]})
elif mode in ("too early", "too late"):
    say("READY", **ready | {"at": ready["at"] + (10**10 if mode == "too late" else -10**10)})
elif mode == "key twice":
    line = json.dumps({"kind": "READY", "run": run, "die": half["die"], **ready})
    os.write(1, (line[:-1] + ', "simulated": true}\n').encode())
elif mode in ("longest line", "too long a line"):  # 64 KiB, or one byte more
    line = json.dumps({"kind": "READY", "run": run, "die": half["die"], **ready})
    os.write(1, (line[:-1] + " " * (65536 + (mode != "longest line") - len(line)) + "}\n").encode())
elif mode == "not simulated":
    say("READY", **ready | {"simulated": False})
elif mode == "extra key":
    say("READY", **ready, context=1)
elif mode == "missing key":
    say("READY", **ready | {"pci": None})
elif mode == "wrong type":
    say("READY", **ready | {"checked": True})
else:
    say("READY", **ready)
if mode == "ready twice":
    say("READY", **ready)
if mode == "half a line":  # the rest of it comes after GO, and makes a good line of it
    os.write(1, b"  ")
if mode == "a byte left":
    time.sleep(0.1)  # and it stays there for a while
if mode == "leaves":
    sys.exit(0)
if mode == "ready, ends, held":
    os.kill(os.getpid(), signal.SIGKILL)
if mode == "mute":
    os.close(1)
if mode == "deaf":
    time.sleep(60)
order = json.loads(sys.stdin.readline() or '{"kind": "gone"}')
if order["kind"] != "GO":
    sys.exit(3)
if mode == "finds it too late":
    time.sleep(max(0, first["until"] - now()) / 1e9)
    say("TROUBLE", step="Barrier", cause="too late to start", at=now())
    say("FAULT", cleanup=[], quarantined=False, at=now())
    sys.exit(3)
if mode == "wrong":
    done["out"] = bytes([out[0] ^ 1]).hex() + out[1:].hex()
if mode == "other lanes":
    done["from"] += 1
if mode == "short":
    done["out"] = done["out"][:-8]
if mode == "not hex":
    done["out"] = "zz" + done["out"][2:]
if mode == "leaves a process":  # it holds nothing of ours, and only its number shows that it is there
    if (between := os.fork()) == 0:
        os.setsid()
        if os.fork() == 0:
            os.closerange(0, 3)
            time.sleep(60)
        os._exit(0)
    os.waitpid(between, 0)  # or a count could find it too
if mode == "helper" and os.fork() == 0:  # it keeps the pipes open and outlives this program, as far as it can
    time.sleep(60)
    os._exit(0)
if mode == "trouble from before":
    time.sleep(0.05)
    say("TROUBLE", **trouble, at=ready["at"])
    sys.exit(3)
done["at"] = ready["at"] - 1 if mode == "back in time" else ready["at"] if mode == "done before GO" else now()
if mode == "old done":  # the right bits, out of an earlier run
    say("DONE", **done | {"run": old})
elif mode == "other die":
    say("DONE", **done | {"die": 1 - half["die"]})
elif mode == "no end":
    say("DONE", end="", **done)
else:
    say("DONE", **done)
if mode == "done twice":
    say("DONE", **done)
if mode == "lingers":
    time.sleep(60)
if mode == "done, killed, held":
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(3 if mode == "bad status" else 0)
