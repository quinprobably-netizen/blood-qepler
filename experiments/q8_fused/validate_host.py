"""Verify a complete packed product against exact sampled dots and the independent panel reducer."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1]/"validation")]
import oracle
import panels
import vectors


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def invoke(exe, args, data, status=0):
    run = subprocess.run([exe, *args], input=data, capture_output=True, timeout=30)
    require(run.returncode == status and not run.stderr, (args, run.returncode, run.stderr[:500]))
    if status:
        require(not run.stdout, "refused input with output")
    return run.stdout


def verify(exe, count):
    m, k = vectors.size(count)
    w, x = vectors.make(count)
    data = w+x
    width = 4*m*13
    output = invoke(exe, [str(count)], data)
    require(len(output) == width*(count+1), "wrong output extent")
    partials, result = output[:-width], output[-width:]
    require(panels.reference(partials, width//16, count) == result, "panel additions disagree")
    # Include the two different ends of the launch, every column and both sides of the 64-row boundary.
    checks = {(i, i) for i in range(5)} | {(m-2,11), (m-1,12)}
    checks.update((r, c) for r in (5, 63, 64, m-4, m-1) for c in range(13))
    for row, column in sorted(checks):
        terms, total = oracle.position(w, x, m, k, row, column)
        offset = 4*(column*m + row)
        for p, value in enumerate(terms + [total]):
            got, = struct.unpack_from("<I", output, p*width + offset)
            require(value == got, (count, row, column, p, hex(value), hex(got)))
    for bad in (data[:-1], data+b"!", b"", b"\x00\x7c" + data[2:],
                w+b"\x01\x00\x80\x7f" + x[4:]):
        invoke(exe, [str(count)], bad, 2)
    for name in ("0", "02", "8a", "13"):
        invoke(exe, [name], b"", 2)
    changes = {}
    for mutation in ("split", "continuous", "flush", "unsigned", "reverse"):
        other = invoke(exe, [str(count), mutation], data)
        require(len(other) == width, "mutation output extent")
        n = sum(other[i:i+4] != result[i:i+4] for i in range(0, width, 4))
        require(n > 0 if mutation != "reverse" or count > 2 else n == 0, (count, mutation, n))
        changes[mutation] = n
    return dict(panels=count, geometry=vectors.coverage(count), shape=[m,13,k], packed=digest(w),
                x=digest(x), parts=digest(partials), y=digest(result), sampled_dots=len(checks),
                sampled_terms=len(checks)*count, changed_final_words=changes, refusals=9)


if __name__ == "__main__":
    print(json.dumps([verify(sys.argv[1], count) for count in (2,8)], indent=2, sort_keys=True))
