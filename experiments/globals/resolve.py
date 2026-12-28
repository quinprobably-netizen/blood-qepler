#!/usr/bin/env python3
"""Load a cubin of the global array family on paper: check the container, resolve the relocations and run the threads.

  resolve.py run CUBIN PTX [ADDRESS...]   place the array at each address, ptxas' source says what to expect
  resolve.py emit PROGRAM FIXTURES        the program's bytes equal ptxas' for every fixture, and they resolve
  resolve.py listing FIXTURES             the decoder agrees with every .sass, and every fixture resolves

Every thread i has to store words[i % n] at out[i % n], and nothing else. That is what the reference kernel does: its
source masks the index before both accesses, so out[n] and later stay untouched however many threads run.

What has to stand in a field follows from the source, from the rest of the file or from the format. No good file is
compared here, except by `emit`. What isn't looked at is listed in NOT_LOOKED_AT and printed. Damaged files are in
damages.py. Written from the ELF and NVIDIA's listings, not from the emitter. No GPU, driver or network.
"""
import re, struct, subprocess, sys
from pathlib import Path

M32 = 0xFFFFFFFF
# The largest tid.x range CUDA allows, then one index for every higher bit. The mask has to take that off as well.
THREADS = [*range(1024), *(1 << k for k in range(10, 32))]
HIGH = 0x5_1234_5000              # always tried: above 4 GiB, and its two halves differ
LOW32, HIGH32 = 0xD, 0xE          # R_CUDA_ABS32_LO_23 and R_CUDA_ABS32_HI_23 in cuobjdump -elf
TOOLKIT = 0x72                    # 114, CUDA 11.4
NOT_LOOKED_AT = (
    "waits in control words: only that each instruction up to EXIT has one, not that it is long enough. That needs "
    "a separate latency analysis",
    "words 0, 1 and 26 of .nv.rel.action: the same in every file of ptxas 11.4.3, but nothing says what they mean",
)


class Bad(Exception):
    def __init__(self, rule, text): super().__init__(f"{rule}: {text}"); self.rule = rule


FIRED = set()                     # rules that refused something, for damages.py


def need(ok, rule, text):
    """Every rule has one place in this file, so its name says which check refused."""
    if ok: return
    FIRED.add(rule)
    raise Bad(rule, text)


def num(b, at, size):
    """A little-endian number. Bytes past the end count as zero, so no read can fail in place of a check."""
    return int.from_bytes(b[at:at + size], "little")


def cstr(blob, at): return blob[at:].split(b"\0", 1)[0].decode("latin-1")
def up(n, alignment): return -(-n // max(alignment, 1)) * max(alignment, 1)


class Section:
    def __init__(self, b, index, at):
        self.index = index
        self.name_at, self.kind = num(b, at, 4), num(b, at + 4, 4)
        self.flags, self.address, self.at, self.size = (num(b, at + k, 8) for k in (8, 16, 24, 32))
        self.link, self.info, self.align, self.stride = num(b, at + 40, 4), num(b, at + 44, 4), num(b, at + 48, 8), num(b, at + 56, 8)
        self.data = b[self.at:self.at + self.size]


class Symbol:
    def __init__(self, sec, index):
        t = sec[".symtab"].data[24 * index:24 * index + 24]
        self.index, self.name = index, cstr(sec[".strtab"].data, num(t, 0, 4))
        self.type, self.binding, self.other, self.section = num(t, 4, 1) & 15, num(t, 4, 1) >> 4, num(t, 5, 1), num(t, 6, 2)
        self.value, self.size = num(t, 8, 8), num(t, 16, 8)


class Sections(dict):
    """By name. A section that isn't there is an empty one."""
    def __missing__(self, name): return Section(b"", 0, 0)


MAGIC = b"\x7fELF\x02\x01\x01\x33\x07" + bytes(7)       # 64 bits, little-endian, CUDA's ABI 7
HEADER = (                        # field, offset, bytes, value
    ("e_type", 16, 2, 2),         # executable
    ("e_machine", 18, 2, 190),    # EM_CUDA
    ("e_version", 20, 4, TOOLKIT),
    ("e_entry", 24, 8, 0),
    ("e_flags", 48, 4, 0x250525), # sm_37, 64-bit addresses
    ("e_ehsize", 52, 2, 64),
    ("e_phentsize", 54, 2, 56),
    ("e_shentsize", 58, 2, 64),
)


def sections(b):
    need(len(b) >= 64, "short file", f"{len(b)} bytes, the ELF header alone has 64")
    need(b[:16] == MAGIC, "magic", "not a 64-bit CUDA ELF")
    for field, at, size, must in HEADER:
        need(num(b, at, size) == must, "header", f"{field} is {num(b, at, size):#x}, must be {must:#x}")
    start, count, names = num(b, 40, 8), num(b, 60, 2), num(b, 62, 2)
    need(start + 64 * count <= len(b), "section table", f"{count} headers at {start:#x} end past the file")
    need(names < count, "name table", f"e_shstrndx is {names} of {count} sections")
    all_ = [Section(b, i, start + 64 * i) for i in range(count)]
    need(not any(b[start:start + 64]), "null section", "header 0 is not empty")
    strings, out = b"".join(s.data for s in all_ if s.index == names), Sections()
    for s in all_[1:]:
        name = cstr(strings, s.name_at)
        need(s.at + s.size <= len(b), "cut off", f"{name} ends at {s.at + s.size:#x}, the file at {len(b):#x}")
        need(name not in out, "section twice", f"two sections named {name}")
        out[name] = s
    return out


def relocations(sec, want):
    """-> ([(place, type)], the array's symbol). One low and one high half, each in the empty immediate of a MOV32I."""
    text, init, rel = f".text.{want.kernel}", ".nv.global.init", f".rel.text.{want.kernel}"
    # A loader finds records by section type. Any that this program doesn't apply would be a silent hole.
    others = [n for n, s in sec.items() if s.kind in (4, 9) and n != rel]
    need(not others, "other relocations", f"this checker does not apply {others}")
    need(rel in sec, "no relocations", f"no {rel}")
    data, code, out, first = sec[rel].data, sec[text].data, [], None
    need(len(data) % 16 == 0, "record size", f"{rel} has {len(data)} bytes, not a multiple of 16")
    for i in range(0, len(data), 16):
        place, kind, number = num(data, i, 8), num(data, i + 8, 4), num(data, i + 12, 4)
        s = Symbol(sec, number)
        first = first or s
        need(kind in (LOW32, HIGH32), "type", f"record at {place:#x} has type {kind:#x}")
        need(kind not in [k for _, k in out], "half twice", f"two records of type {kind:#x}")
        need(24 * number < sec[".symtab"].size, "symbol number", f"record at {place:#x} names symbol {number} of {sec['.symtab'].size // 24}")
        need(s.type == 1, "symbol type", f"record at {place:#x} is against symbol {number} of type {s.type}, not an object")
        need(s.section == sec[init].index, "symbol section", f"record at {place:#x} is against an object in section {s.section}, not {init}")
        need(s.name == want.array, "symbol name", f"record at {place:#x} is against {s.name}, not {want.array}")
        need(number == first.index, "one symbol", f"record at {place:#x} is against symbol {number}, the one before it against {first.index}")
        need(place % 8 == 0, "between instructions", f"record at {place:#x}")
        need(place < len(code), "past the code", f"record at {place:#x}, the code has {len(code):#x} bytes")
        need(place % 64, "control word", f"record at {place:#x}, every eighth word is no instruction")
        word = num(code, place, 8)
        # 32 bits from bit 23. The rest has to be MOV32I into any register.
        need(word & ~(M32 << 23 | 0xFF << 2) == 0x74000000001FC002, "no MOV32I", f"record at {place:#x} stands on {word:#018x}")
        # A REL entry has no addend of its own. The loader would add what stands there.
        need(word >> 23 & M32 == 0, "addend", f"the MOV32I at {place:#x} already holds {word >> 23 & M32:#x}")
        need(place not in [p for p, _ in out], "one place twice", f"two records at {place:#x}")
        out.append((place, kind))
    first = first or Symbol(sec, 0)
    need(len(out) == 2, "missing half", f"records of types {[hex(k) for _, k in out]}, must be {LOW32:#x} and {HIGH32:#x}")
    places = [p for p, _ in out]
    need(places == sorted(places, reverse=True), "record order", f"places {[hex(p) for p in places]}, ptxas writes the last one first")
    need(first.size == 4 * len(want.words), "array size", f"{want.array} has {first.size} bytes, the source {4 * len(want.words)}")
    need(first.value % want.align == 0, "array alignment", f"{want.array} starts at byte {first.value} of {init}, not a multiple of {want.align}")
    need(first.value + first.size <= sec[init].size, "array end", f"{want.array} reaches past {init}")
    return out, first


# .nv.info records: tag, name in cuobjdump -elf
REGCOUNT, EXITS = 0x2F, 0x1C
ATTRIBUTES = {0x2F: "REGCOUNT", 0x23: "MAX_STACK_SIZE", 0x12: "MIN_STACK_SIZE", 0x11: "FRAME_SIZE", 0x37: "CUDA_API_VERSION",
              0x0A: "PARAM_CBANK", 0x19: "CBANK_PARAM_SIZE", 0x17: "KPARAM_INFO", 0x1B: "MAXREG_COUNT", 0x1C: "EXIT_INSTR_OFFSETS"}


def attributes(s, name):
    """-> {tag: values} in the file's order. Format 4 has a size and 32-bit values, format 3 one 16-bit value."""
    out, at = {}, 0
    while at < len(s.data):
        form, tag, short = num(s.data, at, 1), num(s.data, at + 1, 1), num(s.data, at + 2, 2)
        need(form in (3, 4), "attribute format", f"{name} has a record of format {form} at {at:#x}")
        size = short if form == 4 else 0
        need(at + 4 + size <= len(s.data) and size % 4 == 0, "attribute size", f"{name} has a record of {size} bytes at {at:#x}")
        need(tag not in out, "attribute twice", f"{name} has two records {tag:#x}")
        out[tag] = tuple(num(s.data, at + 4 + i, 4) for i in range(0, size, 4)) if form == 4 else (short,)
        at += 4 + size
    return out


def symbols(sec, want):
    """Every symbol has a use, and every field of it follows from that use. -> {use: index}."""
    text, init, bank, actions = f".text.{want.kernel}", ".nv.global.init", f".nv.constant0.{want.kernel}", ".nv.rel.action"
    table, names = sec[".symtab"], {s.index: n for n, s in sec.items()}
    need(len(table.data) % 24 == 0, "symbol table", f"{len(table.data)} bytes, not a multiple of 24")
    need(not any(table.data[:24]), "null symbol", "symbol 0 is not empty")
    uses, last = {}, 0
    for i in range(1, len(table.data) // 24):
        s = Symbol(sec, i)
        # name, binding, CUDA's flags, section, value, size
        use, must = {1: (want.array, (want.array, 0, 0, sec[init].index, 0, 4 * len(want.words))),
                     2: (want.kernel, (want.kernel, 1, 0x10, sec[text].index, 0, sec[text].size)),
                     3: (names.get(s.section), (names.get(s.section), 0, 0, s.section, 0, 0))}.get(s.type, (None, None))
        need(use, "symbol use", f"symbol {i} ({s.name}) has type {s.type} and belongs to nothing")
        need(use not in uses, "symbol twice", f"symbols {uses.get(use)} and {i} both stand for {use}")
        for field, is_, must_be in zip(("name", "binding", "other", "section", "value", "size"),
                                       (s.name, s.binding, s.other, s.section, s.value, s.size), must or ()):
            need(is_ == must_be, "symbol", f"{use}'s {field} is {is_}, must be {must_be}")
        need(s.binding >= last, "symbol order", f"symbol {i} is local and stands after a global one")
        uses[use], last = i, s.binding
    must = {text, init, bank, actions, want.array, want.kernel}
    need(set(uses) >= must, "no symbol", f"none for {sorted(must - set(uses))}")
    need(set(uses) <= must, "extra symbol", f"{sorted(set(uses) - must)}")
    return uses


def container(b, sec, want):
    """Everything around the code. -> (offset of the first parameter in bank 0, registers, exits) as .nv.info says."""
    k = want.kernel
    text, init, rel, bank, info = f".text.{k}", ".nv.global.init", f".rel.text.{k}", f".nv.constant0.{k}", f".nv.info.{k}"
    known = {".shstrtab", ".strtab", ".symtab", ".nv.info", info, ".nv.rel.action", rel, bank, text, init}
    need(set(sec) >= known, "no section", f"{sorted(known - set(sec))}")
    need(set(sec) <= known, "extra section", f"{sorted(set(sec) - known)}")
    start, count, programs, segments = num(b, 40, 8), num(b, 60, 2), num(b, 32, 8), num(b, 56, 2)
    parts = [(0, 64, "the ELF header"), (start, 64 * count, "the section headers"), (programs, 56 * segments, "the program headers"),
             *((s.at, s.size, n) for n, s in sec.items())]
    end, before = 0, None
    for at, size, name in sorted(p for p in parts if p[1]):
        need(at >= end, "overlap", f"{' and '.join(sorted((name, str(before))))} at {at:#x}")
        end, before = at + size, name

    uses = symbols(sec, want)
    index = lambda name: sec[name].index
    general, kernel = attributes(sec[".nv.info"], ".nv.info"), attributes(sec[info], info)
    entry = uses.get(k)
    registers = general.get(REGCOUNT, (0, 0))[-1]
    first = kernel.get(0x0A, (0, 0))[-1] & 0xFFFF
    params = 8 * want.params
    # The code has no instruction that touches a stack. REGCOUNT and EXITS are compared with the code later.
    for name, has, must in (
        (".nv.info", general, {REGCOUNT: (entry, registers), 0x23: (entry, 0), 0x12: (entry, 0), 0x11: (entry, 0)}),
        # One parameter: index 0, ordinal and offset 0, then its size from bit 18 and 0x1f for "in no fixed bank" from bit 12.
        (info, kernel, {0x37: (TOOLKIT,), 0x0A: (uses.get(bank), params << 16 | first), 0x19: (params,),
                        0x17: (0, 0, params << 18 | 0x1F000), 0x1B: (255,), EXITS: kernel.get(EXITS)}),
    ):
        need(list(has) == list(must), "attribute list", f"{name} has {[hex(t) for t in has]}, must be {[hex(t) for t in must]}")
        for tag, values in must.items():
            need(has.get(tag) == values, "attribute", f"{name} {ATTRIBUTES[tag]} is {has.get(tag)}, must be {values}")

    globals_from = min((i for i in range(sec[".symtab"].size // 24) if Symbol(sec, i).binding), default=0)
    shape = {   # type, flags, link, info, alignment, entry size
        ".shstrtab": (3, 0, 0, 0, 1, 0),
        ".strtab": (3, 0, 0, 0, 1, 0),
        ".symtab": (2, 0, index(".strtab"), globals_from, 8, 24),
        ".nv.info": (0x70000000, 0, index(".symtab"), 0, 4, 0),
        info: (0x70000000, 0, index(".symtab"), index(text), 4, 0),
        ".nv.rel.action": (0x7000000B, 0, 0, 0, 8, 8),
        rel: (9, 0, index(".symtab"), index(text), 8, 16),
        bank: (1, 2, 0, index(text), 4, 0),                                       # allocated
        text: (1, 6, index(".symtab"), registers << 24 | (entry or 0), 64, 0),    # allocated, code
        init: (1, 3, 0, 0, want.align, 0),                                        # allocated, writable
    }
    for name, must in shape.items():
        s = sec[name]
        for field, is_, must_be in zip(("type", "flags", "link", "info", "alignment", "entry size", "address"),
                                       (s.kind, s.flags, s.link, s.info, s.align, s.stride, s.address), (*must, 0)):
            need(is_ == must_be, "section", f"{name}'s {field} is {is_:#x}, must be {must_be:#x}")

    need(sec[bank].size == first + params, "bank size", f"{bank} has {sec[bank].size:#x} bytes, parameters end at {first + params:#x}")
    need(not any(sec[bank].data), "bank contents", f"{bank} is not zero, the driver fills it")
    # Three kinds of action, each for the eight bytes of a word: kind, first bit, 8 bits wide.
    rows = [sec[".nv.rel.action"].data[i:i + 8] for i in range(0, sec[".nv.rel.action"].size, 8)]
    need(len(rows) == 27, "action count", f".nv.rel.action has {len(rows)} entries, must be 27")
    for i, row in enumerate(rows[2:26]):
        must_be = bytes((i // 8, 0, i % 8 * 8, 8, 0, 0, 0, 0))
        need(row == must_be, "action", f".nv.rel.action entry {i + 2} is {row.hex()}, must be {must_be.hex()}")

    # One after the other in the order of their headers, with nothing but zeros up to the next alignment.
    end = 64
    for name, s in sorted(sec.items(), key=lambda x: x[1].index):
        need(s.at % max(s.align, 1) == 0, "misaligned", f"{name} starts at {s.at:#x}, not a multiple of {s.align}")
        need(s.at == up(end, s.align), "gap", f"{name} starts at {s.at:#x}, the part before it ends at {end:#x}")
        need(not any(b[end:s.at]), "padding", f"before {name} is not zero")
        end = s.at + s.size
    need(start == up(end, 8), "header gap", f"section headers start at {start:#x}, the last section ends at {end:#x}")
    need(not any(b[end:start]), "last padding", "before the section headers is not zero")
    for name, used in ((".shstrtab", known), (".strtab", set(uses))):
        strings = sec[name].data.split(b"\0")
        has = [s.decode("latin-1") for s in strings[1:-1]]
        need(strings[0] == b"" and strings[-1] == b"", "string table", f"{name} does not start and end with a zero")
        need(len(has) == len(set(has)), "string twice", f"{name} has a name twice")
        # ptxas leaves names of sections it didn't write.
        spare = {".shstrtab", ".strtab", ".symtab", ".symtab_shndx", ".nv.info", info, f".nv.shared.{k}", rel, "_param"}
        need(set(has) <= used | spare, "string", f"{name} has {sorted(set(has) - used - spare)}, which names nothing")

    # What gets loaded: first the program headers, then the read-only and the writable sections.
    need(segments == 3, "segment count", f"{segments} program headers, must be 3")
    need(programs == start + 64 * count, "segment gap", f"program headers start at {programs:#x}, section headers end at {start + 64 * count:#x}")
    need(len(b) == programs + 56 * 3, "file end", f"the file has {len(b):#x} bytes, its last part ends at {programs + 56 * 3:#x}")
    loaded = [[s for s in sec.values() if s.flags & 3 == f] for f in (2, 3)]
    spans = [(min(s.at for s in g), max(s.at + s.size for s in g)) for g in loaded if g]
    for i, (kind, flags, (low, high)) in enumerate(zip((6, 1, 1), (5, 5, 6), ((programs, programs + 56 * 3), *spans))):
        for field, at, size, must_be in (("type", 0, 4, kind), ("flags", 4, 4, flags), ("offset", 8, 8, low), ("address", 16, 8, 0),
                                         ("physical address", 24, 8, 0), ("file size", 32, 8, high - low),
                                         ("memory size", 40, 8, high - low), ("alignment", 48, 8, 8)):
            is_ = num(b, programs + 56 * i + at, size)
            need(is_ == must_be, "segment", f"program header {i}'s {field} is {is_:#x}, must be {must_be:#x}")
    return first, registers, kernel.get(EXITS)


def resolve(code, records, address):
    """The code with the address filled in, as NVIDIA's names for the two types say."""
    code = bytearray(code)
    for place, kind in records:
        half = (address if kind == LOW32 else address >> 32) & M32
        code[place:place + 8] = (num(code, place, 8) | half << 23).to_bytes(8, "little")
    return bytes(code)


# Bits 2-9 destination, 10-17 first source, 23-54 immediate or 23-35 constant word, 42-49 third source.
D, A, I32, I19, C, R3 = 0xFF << 2, 0xFF << 10, M32 << 23, 0x7FFFF << 23, 0x1FFF << 23, 0xFF << 42
OPS = {   # fixed bits: (operand bits, NVIDIA's listing, operation, fields that name a register)
    0x64C03C00001C0002: (D | C, "MOV R{d}, c[0x0][{k:#x}]", "movc", "d"),
    0x74000000001FC002: (D | I32, "MOV32I R{d}, {i:#x}", "movi", "d"),
    0x86400000109C0002: (D, "S2R R{d}, SR_TID.X", "tid", "d"),
    0x20000000001C0000: (D | A | I32, "LOP32I.AND R{d}, R{a}, {i:#x}", "and", "da"),
    0xA0040000001C0001: (D | A | I19 | R3, "IMAD.U32.U32 R{d}.CC, R{a}, {j:#x}, R{r}", "mad", "dar"),
    0xA2100000001C0001: (D | A | I19 | R3, "IMAD.U32.U32.HI.X R{d}, R{a}, {j:#x}, R{r}", "madhi", "dar"),
    0x92100000001C0002: (D | A | C | R3, "IMAD.U32.U32.HI.X R{d}, R{a}, R{r}, c[0x0][{k:#x}]", "madhic", "dar"),
    0x60C40800001C0002: (D | A | C, "ISCADD R{d}.CC, R{a}, c[0x0][{k:#x}], 0x2", "scadd", "da"),
    0xC4800000001C0000: (D | A, "LD.E R{d}, [R{a}]", "ld", "dA"),                 # A: the register and the next one
    0xE4800000001C0000: (D | A, "ST.E [R{a}], R{d}", "st", "dA"),
    0x18000000001C003C: (0, "EXIT", "exit", ""),
    0x12007FFFFC1C003C: (0, "BRA {pc:#x}", "spin", ""),
    0x85800000001C3C02: (0, "NOP", "nop", ""),
}


def decode(code):
    """-> [(offset, operation, fields, listing)]. Bits that are no operand of a known form must match exactly."""
    out = []
    for at in range(0, len(code), 8):
        w = num(code, at, 8)
        if at % 64 == 0:
            need(w >> 58 == 2, "control mark", f"{w:#018x} at {at:#x} is no control word")
            need(w & 3 == 0, "control low bits", f"{w:#018x} at {at:#x} is no control word")
            continue
        hit = [(fixed, v) for fixed, v in OPS.items() if w & ~v[0] == fixed]
        need(hit, "instruction", f"unknown {w:#018x} at {at:#x}")
        _, (_, text, op, registers) = hit[0] if hit else (0, (0, "?", "?", ""))
        f = dict(d=w >> 2 & 255, a=w >> 10 & 255, r=w >> 42 & 255, i=w >> 23 & M32, j=w >> 23 & 0x7FFFF,
                 k=(w >> 23 & 0x1FFF) * 4, pc=at)
        f["registers"] = [f[c.lower()] + (c == "A") for c in registers]
        out.append((at, op, f, text.format(**f)))
    return out


def run(program, tid, constants, memory):
    """One thread. -> (stores, whether the load address carried into its high half, R1 at the end)."""
    r, stores, carried = {255: 0}, {}, False
    carry = factors = None        # of the last addition that sets the carry

    def reg(n): need(n in r, "unwritten register", f"R{n} is read before it is written, at {at:#x}"); return r.get(n, 0)
    def con(k): need(k in constants, "no argument", f"c[0x0][{k:#x}], at {at:#x}"); return constants.get(k, 0)
    def pair(n): need(n % 2 == 0, "odd pair", f"R{n} holds no address, at {at:#x}"); return reg(n) | reg(n + 1) << 32

    for at, op, f, _ in program:
        v = None
        if op == "movc": v = con(f["k"])
        elif op == "movi": v = f["i"]
        elif op == "tid": v = tid
        elif op == "and": v = reg(f["a"]) & f["i"]
        elif op in ("mad", "scadd"):
            factors = reg(f["a"]), f["j"] if op == "mad" else 4
            v = (factors[0] * factors[1] & M32) + (reg(f["r"]) if op == "mad" else con(f["k"]))
            carry = v >> 32
            carried |= op == "mad" and carry > 0
        elif op in ("madhi", "madhic"):
            mine = reg(f["a"]), f["j"] if op == "madhi" else reg(f["r"])
            need(carry is not None, "carry", f"used before it is set, at {at:#x}")
            # The product's high half is zero here for many wrong factors as well.
            need(mine == (factors or mine), "factors", f"the high half at {at:#x} multiplies {mine}, the low half {factors}")
            v = (mine[0] * mine[1] >> 32) + (reg(f["r"]) if op == "madhi" else con(f["k"])) + (carry or 0)
        elif op == "ld":
            a = pair(f["a"])
            need(a in memory, "address", f"thread {tid} loads from {a:#x}, outside the array")
            v = memory.get(a, 0)
        elif op == "st": stores[pair(f["a"])] = reg(f["d"])
        else:
            need(op == "exit", "no exit", f"runs into {op} at {at:#x}")
            break
        # R255 always reads as zero.
        if v is not None and f["d"] != 255: r[f["d"]] = v & M32
    return stores, carried, r.get(1)


class Want:
    """Names, parameters, alignment and contents from the source ptxas compiled."""
    def __init__(self, ptx):
        align, self.array, count, words = re.search(r"\.global \.align (\d+) \.u32 (\S+)\[(\d+)\] = \{([\d, ]+)\};", ptx).groups()
        self.kernel, params = re.search(r"\.entry (\S+)\(([^)]*)\)", ptx).groups()
        self.align, self.words = int(align), [int(w) for w in words.split(",")]
        self.params = params.count(".param .u64")
        assert len(self.words) == int(count) and self.params == params.count(".param") == 1


def prove(b, want, base):
    """-> number of threads whose load address carried. Raises Bad unless every thread i stores words[i % n] at out[i % n]."""
    n = len(want.words)
    need(base % 4 == 0, "base alignment", f"cannot place the array at {base:#x}")
    need(base >= 0, "base below zero", f"cannot place the array at {base:#x}")
    need(base <= (1 << 64) - 4 * n, "base too high", f"cannot place the array at {base:#x}")
    sec = sections(b)
    records, array = relocations(sec, want)
    bank, registers, exits = container(b, sec, want)
    contents = sec[".nv.global.init"].data[array.value:array.value + array.size]
    need(contents == struct.pack(f"<{n}I", *want.words), "contents", f"{want.array} does not hold the source's words")
    code = sec[f".text.{want.kernel}"].data
    out = 0x8_0000_0000 - 4 * (n // 2)   # the store address carries in the middle too
    carried = 0
    for at in (HIGH, base):
        address = at + array.value
        program = decode(resolve(code, records, address))
        memory = {address + 4 * i: w for i, w in enumerate(want.words)}
        constants = {0x44: 0xDEAD, bank: out & M32, bank + 4: out >> 32}
        carried = 0
        for tid in THREADS:
            stores, c, stack = run(program, tid, constants, memory)
            must = {out + 4 * (tid % n): want.words[tid % n]}
            need(stores == must, "result", f"thread {tid} stored {show(stores)}, must be {show(must)}")
            need(stack == constants[0x44], "stack pointer", "R1 is not c[0x0][0x44]")
            carried += c and tid < 1024
    after(code, program, registers, exits)
    return carried


def show(stores): return ", ".join(f"{v:#x} at {k:#x}" for k, v in stores.items()) or "nothing"


def after(code, program, registers, exits):
    """What the container and the control words say about the code."""
    ends = [at for at, op, _, _ in program if op == "exit"]
    end = ends[0] if ends else len(code)
    tail = [op for at, op, _, _ in program if at > end]
    need(tail == ["spin", *["nop"] * (len(tail) - 1)], "tail", f"after EXIT come {tail}, must be a branch to itself and NOPs")
    need(len(code) == up(end + 16, 64), "code size", f"{len(code):#x} bytes, must be {up(end + 16, 64):#x}")
    need(exits == tuple(ends), "exits", f"EXIT_INSTR_OFFSETS is {exits}, the code has {tuple(ends)}")
    highest = max((n for _, _, f, _ in program for n in f["registers"] if n != 255), default=0)
    need(registers == highest + 1, "register count", f"REGCOUNT is {registers}, the code uses R0 to R{highest}")
    for at in range(0, len(code), 8):
        if at % 64 == 0: continue
        # Eight bits for each of the next seven instructions: 0x04 issues it with the next one, 0x20 + n waits n + 1 cycles.
        wait = num(code, at & ~63, 8) >> at % 64 - 6 & 255
        need(at > end or wait == 4 or wait >> 5 == 1, "wait", f"none for the instruction at {at:#x}, its control byte is {wait:#x}")
        need(at <= end or wait == 0, "wait after the end", f"{wait:#x} for the instruction at {at:#x}")


def addresses(n):
    """Below 4 GiB, above it, and in the middle of a carry when the array has more than one word."""
    return [0x1234_5000, HIGH, 0x2_0000_0000 - 4 * (n // 2)]


def fixtures(where):
    out = [(p.stem, p.read_text(), p.with_suffix(".cubin").read_bytes(), p.with_suffix(".sass").read_text())
           for p in sorted(Path(where).glob("*.ptx"))]
    assert len(out) >= 4, "no fixtures"
    return out


def blind():
    for s in NOT_LOOKED_AT: print(f"not looked at: {s}")


def emit(program, where):
    for name, ptx, reference, _ in fixtures(where):
        want = Want(ptx)
        p = subprocess.run([program, want.kernel, want.array, *map(str, want.words)], capture_output=True, timeout=60)
        need(p.returncode == 0, "emit status", f"{name}: exit status {p.returncode}")
        need(p.stdout == reference, "emit bytes", f"{name}: {len(p.stdout)} bytes differ from ptxas' {len(reference)}")
        carried = [prove(p.stdout, want, a) for a in addresses(len(want.words))]
        assert carried[:2] == [0, 0] and (carried[2] == 512) == (len(want.words) > 1), carried
        print(f"{name}: {len(reference)} bytes equal, 1024 threads right at three addresses, {carried[2]} with a carry")
    for args in ([], ["k"], ["k", "t"], ["k", "t", "1", "2", "3"], ["k", "k", "1"], ["k", "t", "01"], ["k", "t", "4294967296"],
                 ["k", "t", "-1"], ["%k", "t", "1"], ["k", "", "1"], ["k", "t", *["1"] * 512], ["k", "WARP_SZ", "1"]):
        p = subprocess.run([program, *args], capture_output=True, timeout=60)
        need((p.returncode, p.stdout) == (2, b""), "emit refusal", f"{args[:4]} gives status {p.returncode} and {len(p.stdout)} bytes")
    print("12 requests outside the family: status 2 and no bytes")


def listing(where):
    for name, ptx, reference, sass in fixtures(where):
        want = Want(ptx)
        code = sections(reference)[f".text.{want.kernel}"].data
        lines = [(int(at, 16), " ".join(t.split())) for at, t in re.findall(r"/\*([0-9a-f]{4})\*/\s+(.*?);", sass)]
        words = [int(w, 16) for w in re.findall(r"/\* 0x([0-9a-f]{16}) \*/", sass)]
        assert words == [w for w, in struct.iter_unpack("<Q", code)], f"{name}: words differ from cuobjdump"
        assert lines == [(at, text) for at, _, _, text in decode(code)], f"{name}: listing differs from cuobjdump"
        # At 0x400000004 both halves are equal, so only the address that is always tried exposes a swap.
        for base in (*addresses(len(want.words)), 0x1_0000_0001 * 4): prove(reference, want, base)
    print("decoder: same words and same text as cuobjdump for every fixture, and every fixture resolves at four addresses")


def main(args):
    match args:
        case ["run", cubin, ptx, *at]:
            want = Want(Path(ptx).read_text())
            for a in [int(x, 0) for x in at] or addresses(len(want.words)):
                n = prove(Path(cubin).read_bytes(), want, a)
                print(f"{want.array} at {a:#x}: out[i] == {want.array}[i] for i < {len(want.words)} after 1024 threads, {n} with a carry")
        case ["emit", program, where]: emit(program, where)
        case ["listing", where]: listing(where)
        case _: sys.exit(__doc__)
    blind()


if __name__ == "__main__":
    try: main(sys.argv[1:])
    except Bad as e: sys.exit(f"refused, {e}")
