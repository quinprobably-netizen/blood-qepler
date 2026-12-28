"""Test inputs. pins.py holds the digest of each, so a change here or in Python's generator is noticed.

`mixed` is R1's generator, unchanged. `edges` puts one chosen addition into each column and surrounds it with -0, which
leaves any other value alone. A mistake in that one addition therefore reaches the result.
"""
import random, struct

SIGN, LEAST, MOST, INF = 1 << 31, 0x00800000, 0x7F7FFFFF, 0x7F800000   # smallest normal, largest finite


def f32(v): return struct.unpack("<f", struct.pack("<I", v))[0]
def bits(x): return struct.unpack("<I", struct.pack("<f", x))[0]


def pack(cols, count):
    return b"".join(struct.pack(f"<{len(cols)}I", *(c[k] for c in cols)) for k in range(count))


def mixed(count, fours, seed, subnormal):
    """Every column cancels somewhere, so a different order of the additions changes many results."""
    rnd = random.Random(seed); n = fours * 4; cols = []
    for i in range(n):
        if i % 64 == 5: c = [-0.0] * count
        elif i % 64 == 7: c = [rnd.choice((0.0, -0.0)) for _ in range(count)]
        elif i % 64 == 9: c = [rnd.uniform(-1, 1) for _ in range(count)]; c[rnd.randrange(count)] = float("inf") * rnd.choice((1, -1))
        elif i % 64 == 11 and subnormal: c = [f32(rnd.randrange(1, 1 << 23) | rnd.getrandbits(1) << 31) for _ in range(count)]
        else:
            c = [rnd.uniform(-2, 2) * 2.0 ** rnd.randrange(-24, 25) for _ in range(count)]
            k = rnd.randrange(1, count); c[k] = -f32(bits(sum(c[:k]))) * rnd.choice((1, 1 + 2**-20))
        cols.append([bits(v) for v in c])
    return pack(cols, count)


# One addition each, as (left, right). `m` is a random 23-bit mantissa, `e` a random exponent field from 60 to 187 and `gap` a
# subnormal, which is the smallest and the largest one in two of every four blocks. `m * r` is 0 in those two.
STEPS = [
    ("tie, even stays", lambda m, e, gap, r: (e << 23 | m & ~1, e - 24 << 23)),
    ("tie, odd goes up", lambda m, e, gap, r: (e << 23 | m | 1, e - 24 << 23)),
    ("just above half", lambda m, e, gap, r: (e << 23 | m & ~1, (m >> 9 & 1) << 31 | e - 24 << 23 | 1)),
    ("just below half", lambda m, e, gap, r: (e << 23 | m | 1, (m >> 9 & 1) << 31 | (e - 24 << 23) - 1)),
    ("normals to subnormal", lambda m, e, gap, r: apart(m, gap)),
    ("normal and subnormal", lambda m, e, gap, r: (LEAST | m * r, gap)),
    ("subnormals to normal", lambda m, e, gap, r: (LEAST - 1 - (m >> 3), LEAST // 2 + 1 + (m >> 3))),
    ("overflow", lambda m, e, gap, r: (MOST - (m >> 2), 254 << 23 | m) if m & 1 else (MOST, 0x73000000)),   # 2**103 is half a step at the top
    ("largest finite stays", lambda m, e, gap, r: (MOST, 0x72FFFFFF - (m >> 1))),
    ("x - x", lambda m, e, gap, r: (e << 23 | m, SIGN | e << 23 | m)),
]


def apart(m, gap):
    """Two normals of opposite sign whose sum is `gap` steps of 2**-149. Below 2**-125 a bit pattern counts those steps."""
    low = LEAST + m % (LEAST - gap); return low + gap, SIGN | low


def whole(count, m, e):
    """Columns that are about the whole chain. All seven are needed only when there are more than two panels."""
    none, x = [SIGN] * count, e << 23 | m
    def at(**kv): return [kv.get(f"p{k}", SIGN) for k in range(count)]
    last = f"p{count - 1}"
    return [none, [0] + none[1:], none[:-1] + [0], at(**{"p0": INF, last: SIGN | x}), at(**{"p0": x, last: SIGN | INF}),
            at(p0=MOST, p1=MOST, **({last: SIGN | MOST} if count > 2 else {})),                 # not finite in this order only
            at(p0=LEAST | 3, p1=SIGN | LEAST, **({last: LEAST} if count > 2 else {}))]          # subnormal on the way


def edges(count, fours):
    """Step k of a chain gets every entry of STEPS, in each lane, in every block, and within the 77 vectors of a short last block."""
    kinds = [(s, k) for k in range(1, count) for s in range(len(STEPS))]; period = len(kinds) + 7
    assert count > 2 and period <= 77 or period <= 256
    rnd, cols = random.Random(20261224), []
    for i in range(fours * 4):
        m, e, where = rnd.getrandbits(23), 60 + rnd.getrandbits(7), rnd.getrandbits(8)
        slot = (i // 4 + 19 * (i % 4)) % period
        if slot >= len(kinds): cols.append(whole(count, m, e)[slot - len(kinds)]); continue
        step, k = kinds[slot]; turn = (i // 1024 + k + i % 4) % 4   # the same for a whole block, so its two ties go wrong in opposite directions
        left, right = STEPS[step][1](m, e, (1, LEAST - 1)[turn] if turn < 2 else 1 + m % (LEAST - 1), turn > 1); flip = SIGN * (turn & 1)
        c = [SIGN] * count; c[where % k], c[k] = left ^ flip, right ^ flip; cols.append(c)
    return pack(cols, count)


def corpora(count, fours):
    return [("mixed 1", mixed(count, fours, 1, True)), ("mixed 2", mixed(count, fours, 2, False)), ("edges", edges(count, fours))]
