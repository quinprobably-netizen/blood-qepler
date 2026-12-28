"""STAND-IN: a line-by-line Python port of sm37/{code,image}.blood, not the Blood program.

It exists so names and variants outside the four-name command line can be compared with ptxas before the
native build is ready. port-source.sha256 names the exact Blood sources it was ported from. check.py refuses
to use it if those sources have changed.
"""
import struct


def rr(op, dst, lhs, rhs): return op | dst << 2 | lhs << 10 | rhs << 23
def c0(op, dst, src, off): assert off % 4 == 0; return rr(op, dst, src, off // 4)


def body(signed, add):
    w = [0x08B010A0B0A010C0, c0(0x64C03C00001C0002, 1, 0, 0x44), rr(0x86400000109C0002, 7, 0, 0),
         rr(0x74000000001FC002, 8, 0, 4), c0(0x60840000001C0002, 2, 7, 0x140), c0(0x60804000001C0002, 3, 255, 0x144),
         c0(0x60C40800001C0002, 4, 7, 0x150), rr(0xC1800000001C0000 if signed else 0xC0800000001C0000, 2, 2, 0),
         0x08A0B0A0FCB010A0, c0(0x92102000001C0002, 5, 7, 0x154), rr(0xC4800000001C0000, 4, 4, 0),
         c0(0x60C40800001C0002, 6, 7, 0x158), c0(0x92102000001C0002, 7, 7, 0x15C),
         rr(0xE5C00000001C9802 if signed else 0xE5C00000001C1802, 0, 0, 2), c0(0x63400000001C0002, 0, 0, 0x148),
         rr(0xE2C00000001C0002 if add else 0xE3400000001C0002, 0, 0, 4),
         0x080000000000BC10, rr(0xE4800000001C0000, 0, 6, 0), 0x18000000001C003C, 0x12007FFFFC1C003C]
    return struct.pack("<24Q", *w, *[0x85800000001C3C02] * 4)


def pad(b, n): b.extend(bytes(-len(b) % n))
def at(b, s): p = len(b); b += s.encode() + b"\0"; return p
def names(): return bytearray(b"\0" + b"".join(s + b"\0" for s in (b".shstrtab", b".strtab", b".symtab", b".symtab_shndx", b".nv.info")))
def u32(*v): return struct.pack(f"<{len(v)}I", *v)
def u64(*v): return struct.pack(f"<{len(v)}Q", *v)


def metadata(b):
    for tag in (0x2F, 0x23, 0x12, 0x11): b += u32(0x80004 | tag << 8, 4, 9 if tag == 0x2F else 0)
    b += u32(0x43704, 0x72, 0x80A04, 2, 0x200140, 0x201903)
    for i in (3, 2, 1, 0): b += u32(0xC1704, 0, i * 0x80001, 0x11F000 if i == 1 else 0x21F400)
    b += u32(0xFF1B03, 0x41C04, 0x90); pad(b, 8)
    b += u64(0x4B, 0x222F0A1008020200)
    for kind in range(3): b += u64(*(0x8000000 | i << 19 | kind for i in range(8)))
    b += u64(0x2C14000000)


def image(name, signed, add, code=None):   # code: the self-test passes broken instructions in a well-formed file
    assert 0 < len(name) <= 63 and all(c == "_" or "a" <= c <= "z" for c in name)
    code, sh, st = code or body(signed, add), names(), names()
    entry = at(st, name)
    text_name, info_name = at(sh, f".text.{name}"), at(sh, f".nv.info.{name}")
    at(sh, f".nv.shared.{name}")
    const_name, rel_name = at(sh, f".nv.constant0.{name}"), at(sh, ".nv.rel.action")
    text_sym = at(st, f".text.{name}"); at(st, f".nv.info.{name}"); at(st, f".nv.shared.{name}")
    const_sym = at(st, f".nv.constant0.{name}"); at(st, "_param"); rel_sym = at(st, ".nv.rel.action")
    p = bytearray(sh + st); pad(p, 8)
    symbols = 64 + len(p)
    for n, attr, size in ((0, 0, 0), (text_sym, 0x80003, 0), (const_sym, 0x70003, 0), (rel_sym, 0x60003, 0), (entry, 0x81012, len(code))):
        p += u32(n, attr) + u64(0, size)
    info = 64 + len(p); metadata(p); bank = 64 + len(p); p += bytes(352); pad(p, 64)
    text = 64 + len(p); p += code; sections = 64 + len(p); programs = sections + 9 * 64
    b = bytearray(u64(0x33010102464C457F, 7) + u32(0xBE0002, 0x72) + u64(0, programs, sections) + u32(0x250525) + struct.pack("<6H", 64, 56, 3, 64, 9, 1))
    b += p
    for n, kind, flags, off, size, link, inf, align, stride in (
            (0, 0, 0, 0, 0, 0, 0, 0, 0), (1, 3, 0, 64, len(sh), 0, 0, 1, 0), (11, 3, 0, 64 + len(sh), len(st), 0, 0, 1, 0),
            (19, 2, 0, symbols, 120, 2, 4, 8, 24), (41, 0x70000000, 0, info, 48, 3, 0, 4, 0),
            (info_name, 0x70000000, 0, info + 48, 100, 3, 8, 4, 0), (rel_name, 0x7000000B, 0, bank - 216, 216, 0, 0, 8, 8),
            (const_name, 1, 2, bank, 352, 0, 8, 4, 0), (text_name, 1, 6, text, len(code), 3, 0x9000004, 64, 0)):
        b += u32(n, kind) + u64(flags, 0, off, size) + u32(link, inf) + u64(align, stride)
    for kind, flags, off, size in ((6, 5, programs, 168), (1, 5, bank, sections - bank), (1, 6, 0, 0)):
        b += u32(kind, flags) + u64(off, 0, 0, size, size, 8)
    return bytes(b)
