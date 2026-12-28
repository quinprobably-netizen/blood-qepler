"""Exact CPU check for a position in a packed Q8_0 product. All FP32 arguments are bit patterns."""
import struct

SIGN = 1 << 31
ONE = 0x3f800000


def units(word):
    """Every finite binary32 number is an integer multiple of 2**-149."""
    if type(word) is not int or not 0 <= word < 1 << 32:
        raise ValueError("not a binary32 encoding")
    exponent, mantissa = divmod(word & (SIGN-1), 1 << 23)
    if exponent == 255:
        raise ValueError("non-finite operand")
    if exponent:
        mantissa = (mantissa + (1 << 23)) << (exponent-1)
    return -mantissa if word & SIGN else mantissa


def rounded(n, fraction, zero=0):
    """Round n * 2**(-149-fraction) exactly once, including at the normal boundary."""
    if n == 0:
        return zero
    sign = SIGN if n < 0 else 0
    n = abs(n)
    drop = max(fraction, n.bit_length()-24)
    mantissa, remainder = divmod(n, 1 << drop)
    twice = remainder << 1
    if twice > 1 << drop or (twice == 1 << drop and mantissa & 1):
        mantissa += 1
    if mantissa == 1 << 24:
        mantissa >>= 1
        drop += 1
    # The leading significand bit contributes the first unit of biased exponent.
    encoded = ((drop - fraction) << 23) + mantissa
    if encoded >= 0x7f800000:
        raise OverflowError("result outside finite binary32")
    return sign | encoded


def fma(a, b, c):
    total = units(a)*units(b) + (units(c) << 149)
    return rounded(total, 149, (a ^ b) & c & SIGN)


def add(a, b):
    return rounded(units(a) + units(b), 0, a & b & SIGN)


def weight(scale, byte):
    if type(scale) is not int or not 0 <= scale < 1 << 16 or type(byte) is not int or not -128 <= byte <= 127:
        raise ValueError("expected a half and a signed byte")
    exponent, mantissa = divmod(scale & 0x7fff, 1024)
    if exponent == 31:
        raise ValueError("non-finite scale")
    # Smallest half is 2**-24, its significand needs at most eleven bits.
    magnitude = (mantissa + (1024 if exponent else 0)) << (125 + max(exponent-1, 0))
    negative = bool(scale & 0x8000) != (byte < 0)
    return rounded(magnitude * abs(byte), 0) | (SIGN if negative else 0)


def at(weights, index):
    """Read signed weight index across the entire row-major matrix."""
    if type(index) is not int or index < 0 or len(weights) % 34 or index >= len(weights)//34 * 32:
        raise ValueError("weight outside packed extent")
    block, slot = divmod(index, 32)
    scale, = struct.unpack_from("<H", weights, 34*block)
    q, = struct.unpack_from("<b", weights, 34*block+2+slot)
    return weight(scale, q)


def fold(partials):
    if len(partials) not in (2, 8):
        raise ValueError("unsupported panel count")
    result = partials[0]
    for value in partials[1:]:
        result = add(result, value)
    return result


def position(weights, activations, m, k, row, column):
    """All 1,024 products in a panel precede the next addition. Return the intermediate bits too."""
    if (m, k) not in ((2048, 2048), (260, 8192)):
        raise ValueError("unknown shape")
    if len(weights) != m*k//32*34 or len(activations) != 13*k*4:
        raise ValueError("incorrect input size")
    if type(row) is not int or type(column) is not int or not (0 <= row < m and 0 <= column < 13):
        raise ValueError("outside output")
    partials = []
    for base in range(0, k, 1024):
        acc = 0
        for i in range(base, base+1024):
            x, = struct.unpack_from("<I", activations, (column*k+i)*4)
            acc = fma(at(weights, row*k+i), x, acc)
        partials.append(acc)
    return partials, fold(partials)
