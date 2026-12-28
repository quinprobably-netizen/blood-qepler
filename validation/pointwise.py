"""CPU oracle for the fixed K80 four-entry contract. No driver or emitter imports."""
import hashlib
import math
import struct

ENTRIES = ("dequant", "offset", "unsigned_weight", "unsigned_offset")
FP32 = struct.Struct("<f")


def inputs():
    """513 lanes, split at 257. Each device sees every byte and must use its own x."""
    q = bytes(i % 256 for i in range(513))
    x = b"".join(FP32.pack(((i * 17) % 73 - 36) / 4) for i in range(len(q)))
    return q, 0.5, x


def rounded(value):
    try:
        result, = FP32.unpack(FP32.pack(value))
    except OverflowError as exc:
        raise ValueError("fixture outside FP32 range") from exc
    if not math.isfinite(result):
        raise ValueError("non-finite fixture")
    return result


def expected(entry, q, scale, x):
    """One block of small finite inputs. Each arithmetic operation rounds separately."""
    if entry not in ENTRIES or not 1 <= len(q) <= 1024 or len(x) != 4 * len(q):
        raise ValueError("unsupported entry or buffer length")
    signed = entry in ("dequant", "offset")
    multiply = entry in ("dequant", "unsigned_weight")
    scale = rounded(scale)
    output = bytearray(len(x))
    for i, (value,) in enumerate(FP32.iter_unpack(x)):
        weight = q[i] - 256 if signed and q[i] >= 128 else q[i]
        product = rounded(weight * scale)
        result = product * value if multiply else product + value
        FP32.pack_into(output, 4 * i, rounded(result))
    return bytes(output)


def matches(entry, output):
    """Check the canonical joined result, independent of reported expected hashes."""
    return type(output) is bytes and output == expected(entry, *inputs())


if __name__ == "__main__":
    for entry in ENTRIES:
        print(hashlib.sha256(expected(entry, *inputs())).hexdigest(), entry)
