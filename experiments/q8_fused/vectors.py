"""Deterministic Q8_0 inputs and an enumeration of the proposed launch geometry."""
from random import Random
import struct

SIZES = {2: (2048, 2048), 8: (260, 8192)}


def size(panels):
    if type(panels) is not int or panels not in SIZES:
        raise ValueError("expected two or eight panels")
    return SIZES[panels]


def make(panels):
    m, k = size(panels)
    rng = Random(0x37c000 + panels)
    packed = bytearray(34*m*k//32)
    values = bytearray(13*k*4)
    # Finite, bounded exponents and independent signs. The maximum dot stays far below overflow.
    for start in range(0, len(packed), 34):
        scale = rng.randrange(0x4800) | (rng.getrandbits(1) << 15)
        struct.pack_into("<H32s", packed, start, scale, rng.randbytes(32))
    for offset in range(0, len(values), 4):
        # Many mantissas, signs and exponents, including both signs of subnormal inputs.
        v = rng.randrange(0x44000000) | (rng.getrandbits(1) << 31)
        struct.pack_into("<I", values, offset, v)

    def row(r, scale, nonzero):
        for i in range(0, k, 32):
            start = (r*k+i)//32*34
            struct.pack_into("<H32x", packed, start, scale)
        for i, val in nonzero.items():
            struct.pack_into("<b", packed, (r*k+i)//32*34 + 2 + i%32, val)

    def column(c, nonzero):
        start = c*k*4
        values[start:start+k*4] = bytes(k*4)
        for i, bits in nonzero.items():
            struct.pack_into("<I", values, start+4*i, bits)

    # (0,0) exposes separate rounding, (1,1) a running sum across a panel boundary.
    row(0, 0x3c01, {0:1, 1:1})
    column(0, {0:0xbf800000, 1:0x3f800001})
    row(1, 0x3c00, {0:1, 1024:1, 1025:1})
    column(1, {0:0x4b800000, 1024:0x3f800000, 1025:0xcb800000})
    # First coefficient of the next, unaligned block, then negative zero in every panel.
    row(2, 0x3c00, {32:1})
    column(2, {32:1})
    row(3, 0x3800, {i:-1 for i in range(1023, k, 1024)})
    column(3, {i:1 for i in range(1023, k, 1024)})
    if panels == 8:
        row(4, 0x3c00, {0:1, 1024:1, 2048:1})
        column(4, {0:0x4b800000, 1024:0x3f800000, 2048:0xcb800000})

    # The final 4-row tile, the last scaled byte and both signed endpoints.
    row(m-1, 0x3c00, {k-1:-128})
    column(12, {k-1:0x3f800000})
    row(m-2, 0x3c00, {k-33:127})
    column(11, {k-33:0x3f800000})
    return bytes(packed), bytes(values)


def coverage(panels):
    """Enumerate the mapping independently of either compiler. Count requests before coalescing."""
    m, k = size(panels)
    terms = set()
    addresses = set()
    arrivals = 0
    for block in range(m//2):
        shared = []
        for t in range(32*panels):
            panel, lane = divmod(t, 32)
            half, column = divmod(lane, 16)
            row = 2*block + half
            start = row*k//32*34 + panel*32*34
            base = min(column,12)*k + panel*1024
            if not (0 <= start <= m*k//32*34 - 32*34 and 0 <= base <= 13*k - 1024):
                raise ValueError("out-of-range read")
            shared.append((row, column, panel))
            arrivals += 1
        for lane in range(32):
            row, column, p = shared[lane]
            if column >= 13:
                continue
            address = row + column*m
            if p or address in addresses or not 0 <= address < m*13:
                raise ValueError("owner")
            addresses.add(address)
            for panel in range(panels):
                term = shared[lane + 32*panel]
                if term != (row, column, panel) or term in terms:
                    raise ValueError("panel ordering")
                terms.add(term)
    if len(addresses) != m*13 or len(terms) != panels*m*13:
        raise ValueError("missing output")
    return dict(stores=len(addresses), panel_terms=len(terms), barrier_arrivals=arrivals,
                inactive_stores=sum(i >= 13*m for i in addresses), shared_bytes=panels*128,
                old_global_scratch=4*panels*m*13, issued_fmas=arrivals*1024, useful_fmas=m*13*k)
