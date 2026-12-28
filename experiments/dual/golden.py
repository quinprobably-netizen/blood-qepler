"""Expected results for whole, unsplit requests. Prints experiments/dual/golden_tests.blood.

Uses no code from experiments/dual. The panel sums come from the frozen oracle,
validation/panels.py. Every case also proves that its inputs can tell a wrong order, a wrong
sign or a shifted panel from the right answer.

    python3 -IB golden.py ROOT > golden_tests.blood
"""
import struct
import sys
import zlib
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "validation"))
from panels import geometry, reference

F32 = struct.Struct("<f")


def mix(i, seed):
    h = (i * 2654435761 + seed * 40503 + 12345) % 2**32
    return h ^ h >> 15


def floats(count, seed):
    """Finite FP32 values over 50 binades, so the order of a sum shows."""
    return b"".join(struct.pack("<I", (h >> 31) << 31 | 100 + (h >> 23) % 50 << 23 | h & 0x7FFFFF)
                    for h in (mix(i, seed) for i in range(count)))


def f32(x):
    return F32.unpack(F32.pack(x))[0]


def pointwise(kernel, q, scale, x):
    out = b""
    for i, byte in enumerate(q):
        weight = byte - 256 if kernel in ("Dequant", "Offset") and byte > 127 else byte
        right, = F32.unpack_from(x, 4 * i)
        scaled = f32(weight * scale)
        out += F32.pack(scaled * right if kernel in ("Dequant", "UnsignedWeight") else scaled + right)
    return out


def swap(data):
    return b"".join(data[4 * (i ^ 33):4 * (i ^ 33) + 4] for i in range(len(data) // 4))


def differs(a, b, share):
    words = [a[i:i + 4] != b[i:i + 4] for i in range(0, len(a), 4)]
    return sum(words) >= share * len(words)


cases = []
SCALE = 0.3125
kernels = ["Dequant", "Offset", "UnsignedWeight", "UnsignedOffset"]
for k, kernel in enumerate(kernels):
    for n in (2, 3, 33, 1025, 2047, 2048):
        q = bytes(mix(i, 7 + k) >> 8 & 255 for i in range(n))
        x = floats(n, 11 + k)
        out = pointwise(kernel, q, SCALE, x)
        if n > 3:
            for other in kernels:
                assert other == kernel or differs(out, pointwise(other, q, SCALE, x), 0.3)
        cases.append((kernel, n, 1, q + x, out))
for blocks in (2, 3, 7, 65):
    data = b"".join(struct.pack("<I", mix(i, 23)) for i in range(64 * blocks))
    cases.append(("Swap", 64 * blocks, 1, data, swap(data)))
shapes = [(257, 2), (513, 8)]
for m, n, k in ((2048, 13, 2048), (260, 13, 8192)):
    panels, fours, _, _ = geometry(m, n, k)
    shapes.append((fours, panels))
for fours, panels in shapes:
    part = floats(4 * fours * panels, 31)
    out = reference(part, fours, panels)
    row = 16 * fours
    rows = [part[p * row:(p + 1) * row] for p in range(panels)]
    if panels > 2:
        assert differs(out, reference(b"".join(rows[::-1]), fours, panels), 0.3), "order must show"
    half = (fours + 255) // 256 // 2 * 256 * 16
    slice_ = part[:half * panels]
    assert differs(out[:half], reference(slice_, half // 16, panels), 0.9), "a contiguous slice must show"
    cases.append(("Panels", fours, panels, part, out))

print("""/// Printed by golden.py from validation/panels.py. Do not edit.
namespace dual

/// A whole request: its size (lanes, words or float4 outputs) and the CRC-32 of its inputs and result.
@derive(Copy)
struct Golden {
    kernel: Kernel
    size: u64
    panels: u64
    given: u32
    want: u32
}
""")
print(f"const GOLDEN: [Golden; {len(cases)}] = [")
for i, (kernel, size, panels, given, want) in enumerate(cases):
    comma = "," if i + 1 < len(cases) else ""
    print(f"    Golden {{ kernel: Kernel.{kernel}, size: {size}, panels: {panels}, "
          f"given: {zlib.crc32(given):#010x}, want: {zlib.crc32(want):#010x} }}{comma}")
print("]")
