"""Check the integer model against host libm and independent binary16 conversion."""
from ctypes import CDLL, c_float
from pathlib import Path
from random import Random
from struct import Struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle

F16, U16 = Struct("<e"), Struct("<H")
F32, U32 = Struct("<f"), Struct("<I")
libm = CDLL("libm.so.6")
libm.fmaf.argtypes = [c_float]*3
libm.fmaf.restype = c_float


def encode(value):
    return U32.unpack(F32.pack(value))[0]


def decode(bits):
    return F32.unpack(U32.pack(bits))[0]


def compare():
    scales = products = ordinary = overflows = 0
    for scale in range(1 << 16):
        if scale & 0x7c00 == 0x7c00:
            continue
        d, = F16.unpack(U16.pack(scale))
        scales += 1
        for byte in (-128, -1, 0, 1, 127, ((scale*67) & 255)-128):
            expected = encode(d * byte)
            if oracle.weight(scale, byte) != expected:
                raise ValueError(("weight", scale, byte, hex(expected)))
            products += 1
    rng = Random(0x37)
    edge = (0, 1, 2, 3, 0x007fffff, 0x00800000, 0x3f7fffff, 0x3f800000, 0x7f7fffff)
    for _ in range(50000):
        a, b, c = [rng.choice((rng.randrange(0x7f800000), rng.choice(edge))) | (rng.randrange(2) << 31)
                   for _ in range(3)]
        result = encode(libm.fmaf(decode(a), decode(b), decode(c)))
        try:
            obtained = oracle.fma(a, b, c)
        except OverflowError:
            if result & 0x7fffffff != 0x7f800000:
                raise
            overflows += 1
            continue
        if obtained != result:
            raise ValueError(("fma", hex(a), hex(b), hex(c), hex(obtained), hex(result)))
        ordinary += 1
    print(f"PASS {scales} finite half encodings, {products} signed products, {ordinary} finite FMA and {overflows} overflows")


if __name__ == "__main__":
    compare()
