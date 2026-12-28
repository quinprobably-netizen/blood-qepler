"""Finite, small FP32 fixtures for two shapes from the panel sum."""
import struct

F32 = struct.Struct("<f")


def geometry(m, n, k):
    """Return panel count, float4 groups, blocks and active lanes in the last block."""
    if (m, n, k) not in {(2048, 13, 2048), (260, 13, 8192)}:
        raise ValueError("outside the two reference shapes")
    groups = m * n // 4
    return k // 1024, groups, (groups + 255) // 256, (groups - 1) % 256 + 1


def reference(part, fours, panels):
    """Add the panels in order. Round each addition, including intermediate results."""
    width = fours * 16
    if fours <= 0 or panels not in (2, 8) or len(part) != panels * width:
        raise ValueError("invalid FP32 panel extent")
    out = bytearray(part[:width])
    for panel in range(1, panels):
        for i in range(0, width, F32.size):
            left, = F32.unpack_from(out, i)
            right, = F32.unpack_from(part, panel * width + i)
            F32.pack_into(out, i, left + right)
    return bytes(out)
