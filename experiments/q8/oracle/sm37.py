"""Read the sm_37 instructions these kernels use from the 64-bit words in the code section. cuobjdump is not involved.

A word is a fixed pattern plus the fields its operands name. Any other bit, such as a rounding mode, a negated operand or
saturation, makes the word unknown and the image is refused. Text is written as cuobjdump writes it, so that the two
can be compared. Each form was seen in ptxas 11.4.3 output for the fixtures or their mutants.
"""
import re

FIELDS = {  # first bit, width, text
    "d": (2, 8, lambda v: reg(v)), "a": (10, 8, lambda v: reg(v)), "b": (23, 8, lambda v: reg(v)), "c": (42, 8, lambda v: reg(v)),
    "p": (5, 3, lambda v: f"P{v}" if v < 7 else None),
    "bank0": (23, 14, lambda v: f"c[0x0][{4 * v:#x}]"),
    "imm19": (23, 19, hex), "imm32": (23, 32, hex), "shift": (42, 5, hex),
    "special": (23, 8, {0x21: "SR_TID.X", 0x25: "SR_CTAID.X"}.get),
    "plus": (23, 24, lambda v: None if v >> 23 else f"+{v:#x}" if v else ""),   # no negative offset has been seen
    "hop": (23, 24, None),
}
FORMS = [  # bits outside the fields, operation, operands
    (0x64C03C0000000002, "MOV", "{d}, {bank0}"),
    (0x740000000003C002, "MOV32I", "{d}, {imm32}"),
    (0x8640000000000002, "S2R", "{d}, {special}"),
    (0xA108000000000001, "IMAD", "{d}, {a}, {imm19}, {c}"),
    (0x9210000000000002, "IMAD.U32.U32.HI.X", "{d}, {a}, {c}, {bank0}"),
    (0x60C4000000000002, "ISCADD", "{d}.CC, {a}, {bank0}, {shift}"),
    (0xB3601C000000001D, "ISETP.GE.U32.AND", "{p}, PT, {a}, {imm19}, PT"),
    (0xB3401C000000001D, "ISETP.GT.U32.AND", "{p}, PT, {a}, {imm19}, PT"),
    (0xC680000000000000, "LD.E.128", "{d}, [{a}{plus}]"),
    (0xE680000000000000, "ST.E.128", "[{a}{plus}], {d}"),
    (0xE2C0000000000002, "FADD", "{d}, {a}, {b}"),
    (0xE2C0800000000002, "FADD.FTZ", "{d}, {a}, {b}"),
    (0x120000000000003C, "BRA", "{hop}"),
    (0x180000000000003C, "EXIT", ""),
    (0x8580000000003C02, "NOP", ""),
]
PREDICATE = 0xF << 18   # register, then a bit for "not"
FORMS = [(base, sum((1 << FIELDS[n][1]) - 1 << FIELDS[n][0] for n in re.findall(r"{(\w+)}", args)), op, args) for base, op, args in FORMS]


def reg(v): return "RZ" if v == 255 else f"R{v}"


def instruction(word, at):
    """-> (predicate, wanted value, operation, operands), or None for a word that is not one of FORMS"""
    for base, free, op, args in FORMS:
        if word & ~(free | PREDICATE) != base: continue
        got = {}
        for n in re.findall(r"{(\w+)}", args):
            first, width, text = FIELDS[n]; v = word >> first & (1 << width) - 1
            got[n] = hex(at + 8 + v - (v >> 23 << 24)) if n == "hop" else text(v)
        p = word >> 18 & 15
        if None in got.values() or p == 15: return None
        args = args.format(**got)
        return None if p == 7 else p & 7, p < 8, op, args.split(", ") if args else []
    return None


def control(word):
    """Every eighth word steers the seven after it, one byte each, between two fixed ends."""
    return word >> 58 == 2 and word & 3 == 0
