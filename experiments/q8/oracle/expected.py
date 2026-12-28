"""What the panel sums must be, computed without check.py's additions.

The host's double sum and the C compiler's conversion to float do the rounding here. check.py's interpreter adds whole
numbers instead. Neither imports the other's arithmetic, so a mistake in one shows as a difference.
"""
import math, struct


def small(x):
    """Subnormals become a zero of the same sign."""
    return math.copysign(0.0, x) if abs(x) < 2.0 ** -126 else x


def plus(x, y, ftz):
    """One binary32 addition, to nearest even. -> (sum, whether finite operands overflowed)"""
    if ftz: x, y = small(x), small(y)
    s = x + y   # rounded to 53 bits, which cannot change the second rounding to 24 (53 >= 2 * 24 + 2)
    try: r, over = struct.unpack("<f", struct.pack("<f", s))[0], False
    except OverflowError: r, over = math.copysign(math.inf, s), True   # pack refuses exactly the sums that round to infinity
    return small(r) if ftz else r, over


def ordered(part, fours, count, ftz):
    """((p0 + p1) + p2) + ... -> (result bytes, indexes whose finite operands overflowed)"""
    n = fours * 4; v = struct.unpack(f"<{n * count}f", part); out, spilled = [], set()
    for i in range(n):
        s = v[i]
        for k in range(1, count):
            s, over = plus(s, v[i + k * n], ftz)
            if over: spilled.add(i)
        out.append(s)
    return struct.pack(f"<{n}f", *out), spilled
