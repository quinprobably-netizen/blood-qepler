"""Digests of the bytes each rehearsal has to publish, from the definition of the kernels. No Blood involved.

    python3 -IB outputs.py > lines for expected.sha256
"""
import hashlib
import struct


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


for kernel in ["dequant", "offset", "unsigned_weight", "unsigned_offset"]:
    for lanes in [1, 33, 257, 1024]:
        out = b""
        for i in range(lanes):
            q = (7 * i + 3) % 256
            if not kernel.startswith("unsigned") and q > 127:
                q -= 256
            x = i % 17 / 4 - 2
            scaled = f32(q * 0.5)
            out += struct.pack("<f", scaled + x if kernel.endswith("offset") else scaled * x)
        print(hashlib.sha256((out.hex() + "\n").encode()).hexdigest(), f"{kernel}-{lanes}.output", sep="  ")
