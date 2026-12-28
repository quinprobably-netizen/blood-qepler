#!/usr/bin/env python3
"""Damaged cubins that resolve.py has to refuse, each with the message it has to give.

  damages.py RESOLVE FIXTURES          all of them. Every rule of resolve.py has to be the reason for at least one
  damages.py RESOLVE FIXTURES bits     flips every bit of two cubins. Only what resolve.py names as not looked at may pass

RESOLVE is a path, so that controls.py can hand over a copy with a rule taken out. A damage that isn't refused with its
message is a line `missed`, tab, name, tab, expected, tab, what happened. A Python error is never a refusal.
"""
import importlib.util, re, struct, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("resolve", sys.argv[1])
resolve = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resolve)
LOW32, HIGH32 = resolve.LOW32, resolve.HIGH32
EQUAL = 0x1_0000_0001 * 4            # both halves of this address are equal

HEADER_FIELDS = {"type": (4, 4), "flags": (8, 8), "address": (16, 8), "link": (40, 4), "info": (44, 4), "alignment": (48, 8), "entry size": (56, 8)}
SYMBOL_FIELDS = {"name": (0, 4), "binding": (4, 1), "other": (5, 1), "section": (6, 2), "value": (8, 8), "size": (16, 8)}
SEGMENT_FIELDS = {"type": (0, 4), "flags": (4, 4), "offset": (8, 8), "address": (16, 8), "physical address": (24, 8),
                  "file size": (32, 8), "memory size": (40, 8), "alignment": (48, 8)}


class File:
    """A good cubin and where its parts are. Offsets come from the file's own tables."""
    def __init__(self, where, name):
        self.b = b = Path(where, f"{name}.cubin").read_bytes()
        self.want = resolve.Want(Path(where, f"{name}.ptx").read_text())
        self.sec = resolve.sections(b)
        self.start, self.programs = struct.unpack_from("<Q", b, 40)[0], struct.unpack_from("<Q", b, 32)[0]
        k = self.want.kernel
        self.text, self.rel, self.bank, self.kinfo = (self.sec[f"{p}{k}"] for p in (".text.", ".rel.text.", ".nv.constant0.", ".nv.info."))
        self.sym, self.strs, self.init, self.info, self.act = (self.sec[n] for n in (".symtab", ".strtab", ".nv.global.init", ".nv.info", ".nv.rel.action"))

    def head(self, s, field): return self.start + 64 * s.index + field
    def get(self, at, size): return int.from_bytes(self.b[at:at + size], "little")

    def put(self, *changes):
        """Each change is (offset, bytes, number) or (offset, data)."""
        c = bytearray(self.b)
        for at, *new in changes:
            data = new[0] if len(new) == 1 else new[1].to_bytes(new[0], "little")
            c[at:at + len(data)] = data
        return bytes(c)

    def word(self, at, value): return self.put((self.text.at + at, 8, value))

    def build(self, new={}, gaps={}, before_sections=0, before_segments=0, extra=None):
        """The whole file again, everything in its place, with other contents for some sections."""
        def pad(alignment): out.extend(bytes(-len(out) % max(alignment, 1)))
        out, heads = bytearray(self.b[:64]), [bytearray(64)]
        for name, s in self.sec.items():
            pad(s.align)
            out += bytes(gaps.get(name, 0))
            h = bytearray(self.b[self.head(s, 0):self.head(s, 64)])
            data = new.get(name, s.data)
            struct.pack_into("<2Q", h, 24, len(out), len(data))
            heads.append(h)
            out += data
        if extra: heads.append(extra)
        pad(8)
        out += bytes(before_sections)
        start = len(out)
        for h in heads: out += h
        out += bytes(before_segments)
        programs = len(out)
        at = lambda s: struct.unpack_from("<2Q", heads[s.index], 24)
        low, (tail, size), (data, bytes_) = at(self.bank)[0], at(self.text), at(self.init)
        out += self.b[self.programs:self.programs + 168]
        for i, (a, n) in enumerate(((programs, 168), (low, tail + size - low), (data, bytes_))):
            for field, v in ((8, a), (32, n), (40, n)): struct.pack_into("<Q", out, programs + 56 * i + field, v)
        struct.pack_into("<2Q", out, 32, programs, start)
        struct.pack_into("<H", out, 60, len(heads))
        return bytes(out)


def reviewed(where):
    """The 39 that a review of version one wrote. 38 of them were accepted. The last two are written
    again from their names, because the record of that script ends before them."""
    g, z, one = (File(where, n) for n in ("global", "zeros", "words1"))
    s, h, p = g.sym, g.head, g.put
    odd = len(g.b) + 1
    duplicate = struct.pack("<I2BH2Q", g.get(s.at + 72, 4), 1, 0, g.init.index, 0, 0)
    first, second = g.b[g.rel.at:g.rel.at + 16], g.b[g.rel.at + 16:g.rel.at + 32]
    movi, movc = 0x74000000001FC002, 0x64C03C00001C0002
    zero = lambda x: p((x.at, bytes(x.size)))
    return [(g if f is None else f, name, message, file) for f, name, message, file in (
        (None, ".symtab link 0", "section: .symtab's link is 0x0, must be 0x2", p((h(s, 40), 4, 0))),
        (None, ".symtab info 0", "section: .symtab's info is 0x0, must be 0x6", p((h(s, 44), 4, 0))),
        (None, ".symtab entry size 0", "section: .symtab's entry size is 0x0, must be 0x18", p((h(s, 56), 8, 0))),
        (None, ".text link 0", "section: .text.global's link is 0x0, must be 0x3", p((h(g.text, 40), 4, 0))),
        (None, ".text info 0", "section: .text.global's info is 0x0, must be 0x6000006", p((h(g.text, 44), 4, 0))),
        (None, ".nv.info link 0", "section: .nv.info's link is 0x0, must be 0x3", p((h(g.info, 40), 4, 0))),
        (None, ".nv.info.global link and info 0", "section: .nv.info.global's link is 0x0, must be 0x3", p((h(g.kinfo, 40), 8, 0))),
        (None, ".nv.constant0 info 0", "section: .nv.constant0.global's info is 0x0, must be 0x9", p((h(g.bank, 44), 4, 0))),
        (None, "array symbol global", "symbol: table's binding is 1, must be 0", p((s.at + 76, 1, 0x11))),
        (None, "array symbol with binding 15", "symbol: table's binding is 15, must be 0", p((s.at + 76, 1, 0xF1))),
        (None, "array symbol with other 0xff", "symbol: table's other is 255, must be 0", p((s.at + 77, 1, 0xFF))),
        (None, "entry symbol zeroed", "symbol use: symbol 6 () has type 0 and belongs to nothing", p((s.at + 144, bytes(24)))),
        (None, ".symtab without its last three", "no symbol: none for ['.nv.constant0.global', '.nv.rel.action', 'global']", p((h(s, 32), 8, 96))),
        (None, "high half against an empty second symbol", "one symbol: record at 0x18 is against symbol 3, the one before it against 4",
         p((s.at + 96, duplicate), (g.rel.at + 12, 4, 4))),
        (None, "array at an odd byte", "array alignment: table starts at byte 1 of .nv.global.init, not a multiple of 4",
         p((h(g.init, 24), 8, len(g.b)), (h(g.init, 32), 8, 17), (s.at + 80, 8, 1)) + b"\0" + g.init.data),
        (None, ".text alignment 1", "section: .text.global's alignment is 0x1, must be 0x40", p((h(g.text, 48), 8, 1))),
        (None, ".nv.global.init alignment 0", "section: .nv.global.init's alignment is 0x0, must be 0x4", p((h(g.init, 48), 8, 0))),
        (None, ".rel.text alignment 1", "section: .rel.text.global's alignment is 0x1, must be 0x8", p((h(g.rel, 48), 8, 1))),
        (None, ".text at an odd offset", "misaligned: .text.global starts at 0x8f9, not a multiple of 64", p((h(g.text, 24), 8, odd)) + b"\0" + g.text.data),
        (None, ".nv.info zeroed", "attribute format: .nv.info has a record of format 0 at 0x0", zero(g.info)),
        (None, ".nv.info.global zeroed", "attribute format: .nv.info.global has a record of format 0 at 0x0", zero(g.kinfo)),
        (None, ".nv.info.global empty", "attribute list: .nv.info.global has [], must be ['0x37', '0xa', '0x19', '0x17', '0x1b', '0x1c']", p((h(g.kinfo, 32), 8, 0))),
        (None, ".nv.constant0 empty", "bank size: .nv.constant0.global has 0x0 bytes, parameters end at 0x148", p((h(g.bank, 32), 8, 0))),
        (None, ".nv.rel.action zeroed", "action: .nv.rel.action entry 2 is 0000000000000000, must be 0000000800000000", zero(g.act)),
        (None, "no program headers", "segment count: 0 program headers, must be 3", p((32, 8, 0), (56, 2, 0))),
        (None, ".text flags 0", "section: .text.global's flags is 0x0, must be 0x6", p((h(g.text, 8), 8, 0))),
        (None, ".nv.global.init flags 0", "section: .nv.global.init's flags is 0x0, must be 0x3", p((h(g.init, 8), 8, 0))),
        (None, ".nv.constant0 flags 0", "section: .nv.constant0.global's flags is 0x0, must be 0x2", p((h(g.bank, 8), 8, 0))),
        (None, "e_type and e_shentsize 0", "header: e_type is 0x0, must be 0x2", p((16, 2, 0), (58, 2, 0))),
        (None, "records reversed", "record order: places ['0x18', '0x38'], ptxas writes the last one first", p((g.rel.at, second + first))),
        (None, ".nv.info over the ELF header", "overlap: .nv.info and the ELF header at 0x0", p((h(g.info, 24), 8, 0))),
        (None, ".nv.info.global over .text", "overlap: .nv.info.global and .text.global at 0x500", p((h(g.kinfo, 24), 8, g.text.at))),
        (None, ".nv.constant0 over .nv.global.init", "overlap: .nv.constant0.global and .nv.global.init at 0x580", p((h(g.bank, 24), 8, g.init.at))),
        (z, ".nv.global.init over .nv.constant0", f"overlap: .nv.constant0.lookup and .nv.global.init at {z.bank.at:#x}", z.put((z.head(z.init, 24), 8, z.bank.at))),
        (None, ".nv.rel.action over the section headers", "overlap: .nv.rel.action and the section headers at 0x590", p((h(g.act, 24), 8, g.start))),
        (None, "waits of a control word zeroed", "wait: none for the instruction at 0x8, its control byte is 0x0", g.word(0, 0x0800000000000000)),
        (None, "EXIT and BRA are NOPs", "no exit: runs into nop at 0x70", p((g.text.at + 0x70, struct.pack("<2Q", *[0x85800000001C3C02] * 2)))),
        (one, "addresses in R3 and R5", "odd pair: R3 holds no address, at 0x30", one.put((one.text.at + 16, struct.pack("<6Q", movi | 3 << 2,
            movc | 0x50 << 23 | 5 << 2, movi | 4 << 2, movc | 0x51 << 23 | 6 << 2, 0xC4800000001C0000 | 3 << 10 | 2 << 2, 0xE4800000001C0000 | 5 << 10 | 2 << 2)))),
        (one, "value through R255", f"result: thread 0 stored 0x0 at 0x800000000, must be {one.want.words[0]:#x} at 0x800000000",
         one.put((one.text.at + 48, struct.pack("<2Q", 0xC4800000001C0000 | 2 << 10 | 255 << 2, 0xE4800000001C0000 | 4 << 10 | 255 << 2)))),
    )]


def first_version(f):
    """The 67 that version one refused, for one cubin. Only the rule is given."""
    b, get, put, head, rel, text, sym = f.b, f.get, f.put, f.head, f.rel, f.text, f.sym
    n = len(f.want.words)
    hi, lo = rel.at, rel.at + 16          # ptxas writes the high half first
    place = {r: get(r, 8) for r in (hi, lo)}
    out = []
    for name, r in (("high", hi), ("low", lo)):
        for t in (0, 1, 0xC, 0xF, 0x4B, 0x10000 | get(r + 8, 4)): out.append((f"{name} half with type {t:#x}", "type", put((r + 8, 4, t))))
        for s in (0, 1, 2, 4, 5, 6): out.append((f"{name} half against symbol {s}", "symbol type", put((r + 12, 4, s))))
        out.append((f"{name} half against symbol 7, which does not exist", "symbol number", put((r + 12, 4, 7))))
        for d in (-8, 8, 4, 1):
            to = place[r] + d
            out.append((f"{name} half moved by {d}", "between instructions" if to % 8 else "no MOV32I" if to % 64 else "control word", put((r, 8, to))))
        out.append((f"{name} half on a control word", "control word", put((r, 8, 64))))
        out.append((f"{name} half past the code", "past the code", put((r, 8, text.size))))
        out.append((f"{name} half in an occupied immediate", "addend", f.word(place[r], get(text.at + place[r], 8) | 1 << 23)))
    out += [
        ("both halves on one instruction", "one place twice", put((lo, 8, place[hi]))),
        ("halves swapped", "address", put((hi + 8, 4, LOW32), (lo + 8, 4, HIGH32))),
        ("two high halves", "half twice", put((lo + 8, 4, HIGH32))),
        ("two low halves", "half twice", put((hi + 8, 4, LOW32))),
        # The bytes after the table are the empty constant bank.
        ("low half twice, high half once", "half twice", put((head(rel, 32), 8, 48), (rel.at + 32, 8, place[lo]), (rel.at + 40, 8, get(lo + 8, 8)))),
        ("low entry missing", "missing half", put((head(rel, 32), 8, 16))),
        ("high entry missing", "missing half", put((head(rel, 32), 8, 16), (head(rel, 24), 8, lo))),
        ("both entries missing", "missing half", put((head(rel, 32), 8, 0))),
        ("table not marked as relocations", "section", put((head(rel, 4), 4, 1))),
        ("table under another name", "other relocations", put((head(rel, 0), 4, rel.name_at + 1))),
        ("no relocation table at all", "no relocations", put((head(rel, 0), 4, rel.name_at + 1), (head(rel, 4), 4, 1))),
        ("table for another section", "section", put((head(rel, 44), 4, 8))),
        ("second table", "other relocations", put((head(f.info, 4), 4, 9))),
        ("symbol moved past its section", "array end", put((sym.at + 80, 8, 4))),
        ("no array section", "section", put((head(f.init, 4), 4, 8))),
        ("two sections of one name", "section twice", put((head(rel, 0), 4, text.name_at))),
        ("section past the end", "cut off", put((head(rel, 32), 8, len(b)))),
        ("section table past the end", "section table", put((60, 2, 999))),
        ("other processor", "header", put((48, 4, 0x250523))),
        ("not a CUDA file", "magic", put((7, 1, 0))),
        ("one word of the array changed", "contents", put((f.init.at, 1, b[f.init.at] ^ 1))),
        ("control word overwritten", "control mark", f.word(0, 0)),
        ("unknown instruction", "instruction", f.word(8, 0)),
        ("argument that does not exist", "no argument", f.word(8, 0x64C03C00001C0002 | 0x100 << 23 | 1 << 2)),
        ("no exit", "no exit", b.replace(struct.pack("<Q", 0x18000000001C003C), struct.pack("<Q", 0x85800000001C3C02))),
        ("store before its address is known", "unwritten register", f.word(8, 0xE4800000001C1008)),
    ]
    if n > 1: out += [
        ("wrong mask", "result", f.word(0x20, get(text.at + 0x20, 8) & ~(1 << 23))),
        ("carry never set", "carry", f.word(0x30, 0x74000000001FC00A)),
    ]
    return [(f, *x) for x in out]


def fields(f):
    """One wrong value for every field of every section, symbol and program header, and for every attribute."""
    out = []
    names = {s.index: n for n, s in f.sec.items()}
    for name, s in f.sec.items():
        for field, (at, size) in HEADER_FIELDS.items():
            is_ = f.get(f.head(s, at), size)
            wrong = is_ + 16                  # never one of the relocation types
            out.append((f"{name}, {field}", f"section: {name}'s {field} is {wrong:#x}, must be {is_:#x}", f.put((f.head(s, at), size, wrong))))
    text = lambda at: f.strs.data[at:].split(b"\0")[0].decode()
    for i in range(1, 7):
        at0 = f.sym.at + 24 * i
        kind, home = f.get(at0 + 4, 1) & 15, f.get(at0 + 6, 2)
        use = names[home] if kind == 3 else text(f.get(at0, 4))
        for field, (at, size) in SYMBOL_FIELDS.items():
            is_ = shown = f.get(at0 + at, size)
            wrong = new = is_ + 1
            if field == "name": shown, wrong = use, text(new)
            if field == "binding": shown, wrong, new = is_ >> 4, is_ >> 4 ^ 2, is_ ^ 0x20
            message = f"symbol: {use}'s {field} is {wrong}, must be {shown}"
            if kind == 3 and field == "section":      # then it stands for another section, and has the wrong name for that
                new = f.strs.index
                message = f"symbol: .strtab's name is {use}, must be .strtab"
            if kind == 1 and field == "name": message = f"symbol name: record at {f.get(f.rel.at, 8):#x} is against {wrong}, not {use}"
            if kind == 1 and field == "section":
                message = f"symbol section: record at {f.get(f.rel.at, 8):#x} is against an object in section {wrong}, not .nv.global.init"
            if kind == 1 and field == "value": message = f"array alignment: {use} starts at byte 1 of .nv.global.init, not a multiple of 4"
            if kind == 1 and field == "size": message = f"array size: {use} has {wrong} bytes, the source {shown}"
            out.append((f"symbol {i}, {field}", message, f.put((at0 + at, size, new))))
    for i in range(3):
        for field, (at, size) in SEGMENT_FIELDS.items():
            is_ = f.get(f.programs + 56 * i + at, size)
            out.append((f"program header {i}, {field}", f"segment: program header {i}'s {field} is {is_ + 1:#x}, must be {is_:#x}",
                        f.put((f.programs + 56 * i + at, size, is_ + 1))))
    for field, at, size, must in (("e_type", 16, 2, 2), ("e_machine", 18, 2, 190), ("e_version", 20, 4, 0x72), ("e_entry", 24, 8, 0),
                                  ("e_flags", 48, 4, 0x250525), ("e_ehsize", 52, 2, 64), ("e_phentsize", 54, 2, 56), ("e_shentsize", 58, 2, 64)):
        out.append((field, f"header: {field} is {must + 1:#x}, must be {must:#x}", f.put((at, size, must + 1))))
    # section, offset of the value, its name, wrong values, right ones
    exit_ = f.get(f.kinfo.at + 0x30, 4)
    for s, at, size, new, name, wrong, right in (
        (f.info, 4, 4, 3, "REGCOUNT", (3, 6), (6, 6)), (f.info, 16, 4, 3, "MAX_STACK_SIZE", (3, 0), (6, 0)),
        (f.info, 20, 4, 8, "MAX_STACK_SIZE", (6, 8), (6, 0)), (f.info, 28, 4, 0, "MIN_STACK_SIZE", (0, 0), (6, 0)),
        (f.info, 32, 4, 8, "MIN_STACK_SIZE", (6, 8), (6, 0)), (f.info, 40, 4, 5, "FRAME_SIZE", (5, 0), (6, 0)),
        (f.info, 44, 4, 8, "FRAME_SIZE", (6, 8), (6, 0)),
        (f.kinfo, 4, 4, 0x71, "CUDA_API_VERSION", (0x71,), (0x72,)), (f.kinfo, 12, 4, 3, "PARAM_CBANK", (3, 0x80140), (4, 0x80140)),
        (f.kinfo, 18, 2, 4, "PARAM_CBANK", (4, 0x40140), (4, 0x80140)), (f.kinfo, 22, 2, 4, "CBANK_PARAM_SIZE", (4,), (8,)),
        (f.kinfo, 28, 4, 1, "KPARAM_INFO", (1, 0, 0x21F000), (0, 0, 0x21F000)), (f.kinfo, 32, 4, 1, "KPARAM_INFO", (0, 1, 0x21F000), (0, 0, 0x21F000)),
        (f.kinfo, 36, 4, 0x11F000, "KPARAM_INFO", (0, 0, 0x11F000), (0, 0, 0x21F000)), (f.kinfo, 42, 2, 63, "MAXREG_COUNT", (63,), (255,)),
    ):
        where = ".nv.info" if s is f.info else f".nv.info.{f.want.kernel}"
        out.append((f"{name} {wrong}", f"attribute: {where} {name} is {wrong}, must be {right}", f.put((s.at + at, size, new))))
    out.append(("EXIT_INSTR_OFFSETS one instruction early", f"exits: EXIT_INSTR_OFFSETS is ({exit_ - 8},), the code has ({exit_},)", f.put((f.kinfo.at + 0x30, 4, exit_ - 8))))
    return [(f, *x) for x in out]


def added(where):
    """One or more for each rule that nothing above reaches, most of them files that are right in everything else."""
    g, one = File(where, "global"), File(where, "words1")
    p, s, k, movi = g.put, g.sym, "global", 0x74000000001FC002
    entry = lambda i: g.b[s.at + 24 * i:s.at + 24 * i + 24]
    symtab = lambda *order: b"".join(entry(i) for i in order)
    code = g.text.data
    grown = code + struct.pack("<8Q", 0x0800000000000000, *[0x85800000001C3C02] * 7)
    names = g.sec[".shstrtab"].data
    debug = struct.pack("<2I4Q2I2Q", len(names), 1, 0, 0, g.start, 0, 0, 0, 1, 0)
    count = lambda n: {".nv.info": g.info.data[:8] + bytes([n]) + g.info.data[9:]}
    waits = lambda at, slot, v: p((g.text.at + at, 8, g.get(g.text.at + at, 8) & ~(255 << 2 + 8 * slot) | v << 2 + 8 * slot))
    assert g.build() == g.b and one.build() == one.b
    # Relocations, the array and its address
    out = [
        ("array symbol one word short", "array size: table has 12 bytes, the source 16", p((s.at + 88, 8, 12))),
        ("array symbol empty", "array size: table has 0 bytes, the source 16", p((s.at + 88, 8, 0))),
        ("array one word later", "array end: table reaches past .nv.global.init", p((s.at + 80, 8, 4))),
        ("array one word later, section long enough", "symbol: table's value is 4, must be 0",
         g.build({".nv.global.init": bytes(4) + g.init.data, ".symtab": p((s.at + 80, 8, 4))[s.at:s.at + s.size]})),
        ("array symbol weak", "symbol: table's binding is 2, must be 0", p((s.at + 76, 1, 0x21))),
        ("low half one instruction early", "no MOV32I: record at 0x10 stands on 0x86400000109c0002", p((g.rel.at + 16, 8, 0x10))),
        ("low half one instruction late", "no MOV32I: record at 0x20 stands on 0x20000000019c0000", p((g.rel.at + 16, 8, 0x20))),
        ("high half one instruction late", "control word: record at 0x40, every eighth word is no instruction", p((g.rel.at, 8, 0x40))),
        ("low half at the constant 4", "addend: the MOV32I at 0x28 already holds 0x4", p((g.rel.at + 16, 8, 0x28))),
        ("low half of table+4", "addend: the MOV32I at 0x18 already holds 0x4", g.word(0x18, movi | 4 << 23 | 3 << 2)),
        ("high half of table+4", "addend: the MOV32I at 0x38 already holds 0x4", g.word(0x38, movi | 4 << 23 | 3 << 2)),
        ("both halves are the low one", "half twice: two records of type 0xd", p((g.rel.at + 8, 4, LOW32))),
        ("halves swapped", "address: thread 0 loads from 0x1234500000000005, outside the array", p((g.rel.at + 8, 4, LOW32), (g.rel.at + 24, 4, HIGH32))),
        ("record at offset 0, where a MOV32I stands", "control word: record at 0x0, every eighth word is no instruction",
         p((g.text.at, 8, movi | 3 << 2), (g.rel.at + 16, 8, 0))),
        ("table one byte short", "record size: .rel.text.global has 31 bytes, not a multiple of 16", p((g.head(g.rel, 32), 8, 31))),
        # The container
        ("63 bytes", "short file: 63 bytes, the ELF header alone has 64", g.b[:63]),
        ("name table that isn't there", "name table: e_shstrndx is 11 of 11 sections", p((62, 2, 11))),
        ("header 0 used", "null section: header 0 is not empty", p((g.start + 4, 4, 1))),
        (".nv.rel.action renamed", "no section: ['.nv.rel.action']", p((g.head(g.act, 0), 4, g.act.name_at + 1))),
        ("another section", "extra section: ['.debug']", g.build({".shstrtab": names + b".debug\0"}, extra=debug)),
        ("symbol table one byte short", "symbol table: 167 bytes, not a multiple of 24", p((g.head(s, 32), 8, 167))),
        ("symbol 0 used", "null symbol: symbol 0 is not empty", p((s.at + 8, 8, 1))),
        ("two symbols for one section", "symbol twice: symbols 4 and 5 both stand for .nv.rel.action", p((s.at + 96, entry(5)))),
        ("entry symbol before a local one", "symbol order: symbol 6 is local and stands after a global one", g.build({".symtab": symtab(0, 1, 2, 3, 4, 6, 5)})),
        ("symbol for .strtab", "extra symbol: ['.strtab']", g.build({
            ".strtab": g.strs.data + b".strtab\0", ".symtab": symtab(*range(6)) + struct.pack("<I2BH2Q", g.strs.size, 3, 0, 2, 0, 0) + entry(6)})),
        ("attribute past the end", "attribute size: .nv.info.global has a record of 8 bytes at 0x2c", p((g.kinfo.at + 0x2E, 2, 8))),
        ("attribute of three bytes", "attribute size: .nv.info.global has a record of 3 bytes at 0x0", p((g.kinfo.at + 2, 2, 3))),
        ("two register counts", "attribute twice: .nv.info has two records 0x2f", p((g.info.at + 13, 1, 0x2F))),
        ("another attribute", "attribute list: .nv.info has ['0x2f', '0x24', '0x12', '0x11'], must be ['0x2f', '0x23', '0x12', '0x11']", p((g.info.at + 13, 1, 0x24))),
        ("one register more", "register count: REGCOUNT is 7, the code uses R0 to R5", p((g.info.at + 8, 4, 7), (g.head(g.text, 47), 1, 7))),
        ("one register less", "register count: REGCOUNT is 5, the code uses R0 to R5", p((g.info.at + 8, 4, 5), (g.head(g.text, 47), 1, 5))),
        ("register count in .nv.info alone", "section: .text.global's info is 0x6000006, must be 0x7000006", g.build(count(7))),
        ("parameter in the constant bank", "bank contents: .nv.constant0.global is not zero, the driver fills it", p((g.bank.at + 0x140, 1, 1))),
        ("parameters 4 bytes later", "bank size: .nv.constant0.global has 0x148 bytes, parameters end at 0x14c", p((g.kinfo.at + 16, 2, 0x144))),
        ("parameters 4 bytes later, longer bank", "no argument: c[0x0][0x140], at 0x58",
         g.build({f".nv.constant0.{k}": bytes(0x14C), f".nv.info.{k}": g.kinfo.data[:16] + b"\x44" + g.kinfo.data[17:]})),
        ("one action less", "action count: .nv.rel.action has 26 entries, must be 27", g.build({".nv.rel.action": g.act.data[:-8]})),
        ("last action for another byte", "action: .nv.rel.action entry 25 is 0200300800000000, must be 0200380800000000", p((g.act.at + 25 * 8 + 2, 1, 0x30))),
        ("eight bytes before .nv.info", "gap: .nv.info starts at 0x250, the part before it ends at 0x248", g.build(gaps={".nv.info": 8})),
        ("something before the code", "padding: before .text.global is not zero", p((g.text.at - 1, 1, 1))),
        ("eight bytes before the section headers", "header gap: section headers start at 0x598, the last section ends at 0x590", g.build(before_sections=8)),
        ("eight bytes before the program headers", "segment gap: program headers start at 0x858, section headers end at 0x850", g.build(before_segments=8)),
        ("one byte more", "file end: the file has 0x8f9 bytes, its last part ends at 0x8f8", g.b + b"\0"),
        ("string table without its end", "string table: .strtab does not start and end with a zero", g.build({".strtab": g.strs.data[:-1]})),
        ("string table without its start", "string table: .strtab does not start and end with a zero", p((g.strs.at, 1, 65))),
        ("a name twice", "string twice: .strtab has a name twice", g.build({".strtab": g.strs.data + b"_param\0"})),
        ("name of nothing", "string: .strtab has ['.nv.sharee.global'], which names nothing", p((g.b.index(b".nv.shared.global", g.strs.at) + 9, 1, 101))),
        # The code
        ("control word with a low bit", "control low bits: 0x08b010a010a010c1 at 0x0 is no control word", g.word(0, 0x08B010A010A010C1)),
        ("high half of the address with factor 5", "factors: the high half at 0x48 multiplies (0, 5), the low half (0, 4)", g.word(0x48, 0xA2100C00029C000D)),
        ("mask that lets bit 20 through", "address: thread 1048576 loads from 0x512745000, outside the array", g.word(0x20, 0x20000000019C0000 | 1 << 43)),
        ("R1 is the parameter", "stack pointer: R1 is not c[0x0][0x44]", g.word(8, 0x64C03C00281C0006)),
        ("NOP after EXIT", "tail: after EXIT come ['nop'], must be a branch to itself and NOPs", g.word(0x78, 0x85800000001C3C02)),
        ("64 bytes of NOPs more", "code size: 0xc0 bytes, must be 0x80",
         g.build({f".text.{k}": grown, ".symtab": s.data[:-8] + struct.pack("<Q", len(grown))})),
        ("no wait before EXIT", "wait: none for the instruction at 0x68, its control byte is 0x0", waits(0x40, 4, 0)),
        ("wait after EXIT", "wait after the end: 0x20 for the instruction at 0x78", waits(0x40, 6, 0x20)),
    ]
    out = [(g, *x) for x in out]
    out.append((one, "something after the array", "last padding: before the section headers is not zero", one.put((one.start - 1, 1, 1))))
    return out


def outcome(f, file, base):
    try: resolve.prove(file, f.want, base)
    except resolve.Bad as e: return str(e)
    return "accepted"


def rules(): return set(re.findall(r'need\([^\n]*?, "((?!emit)[a-z][^"]*)", f?"', Path(sys.argv[1]).read_text(), re.I))


def everything(where):
    groups = [("of the first version", first_version(File(where, "global")) + first_version(File(where, "words1"))),
              ("of the review", reviewed(where)),
              ("one for each field", fields(File(where, "global")) + fields(File(where, "words1"))),
              ("new", added(where))]
    assert [len(x) for _, x in groups[:2]] == [134, 39]
    missed, reasons = 0, set()
    def check(name, expected, got):
        nonlocal missed
        reasons.add(expected.split(":")[0])
        if expected in (got, got.split(":")[0]): return True
        missed += 1
        print(f"missed\t{name}\t{expected}\t{got}")
    for group, damages in groups:
        for f, name, expected, file in damages:
            assert file != f.b, name
            if check(name, expected, outcome(f, file, EQUAL)) and group in ("of the review", "new"): print(f"refused, {name}: {expected}")
        print(f"{len(damages)} {group}")
    g = File(where, "global")
    for base, expected in ((0x1002, "base alignment: cannot place the array at 0x1002"), (-16, "base below zero: cannot place the array at -0x10"),
                           ((1 << 64) - 12, "base too high: cannot place the array at 0xfffffffffffffff4")):
        check(f"address {base:#x}", expected, outcome(g, g.b, base))
    for name in ("global", "words1", "zeros"):
        f = File(where, name)
        for base in (EQUAL, 0, (1 << 64) - 4 * len(f.want.words)):
            if (got := outcome(f, f.b, base)) != "accepted": sys.exit(f"the good {name} at {base:#x}: {got}")
    unused = rules() - reasons
    if missed or unused: sys.exit(f"{missed} damages missed, rules without a damage: {sorted(unused)}")
    print(f"{sum(len(x) for _, x in groups)} damaged files refused with the right reason, all {len(rules())} rules used")


def bits(where):
    for name in ("global", "words1"):
        f = File(where, name)
        # What NOT_LOOKED_AT says: three words of .nv.rel.action, and how long a wait is.
        free = {8 * (f.act.at + 8 * w) + i for w in (0, 1, 26) for i in range(64)}
        exit_ = f.get(f.kinfo.at + 0x30, 4)
        for at in range(8, exit_ + 1, 8):
            if at % 64 == 0: continue
            bit = 8 * (f.text.at + (at & ~63)) + at % 64 - 6
            wait = f.get(f.text.at + (at & ~63), 8) >> at % 64 - 6 & 255
            free |= {bit + 5} if wait == 4 else {bit + i for i in range(5)}
        passed = set()
        for i in range(8 * len(f.b)):
            if outcome(f, f.put((i // 8, 1, f.b[i // 8] ^ 1 << i % 8)), EQUAL) == "accepted": passed.add(i)
        if passed != free: sys.exit(f"{name}: passed but not named {sorted(passed - free)}, named but refused {sorted(free - passed)}")
        print(f"{name}: {8 * len(f.b) - len(passed)} of {8 * len(f.b)} single bits refused, the other {len(passed)} are named as not looked at")


if __name__ == "__main__":
    if len(sys.argv) == 3: everything(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[3] == "bits": bits(sys.argv[2])
    else: sys.exit(__doc__)
