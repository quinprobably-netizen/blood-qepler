#!/usr/bin/env python3
"""Offline checker for sm_37 cubins of the form out[i] = in[i ^ MASK], 64 lanes per block, 32 <= MASK <= 63.

  check.py file CUBIN KERNEL MASK   layout and meaning of one file, without a reference
  check.py same CUBIN REFERENCE     every byte
  check.py selftest REFERENCE       damage the ptxas file on purpose; the predicted rule must notice
  check.py emit EMIT REFERENCE      command line contract of an emitter, and every byte of its swap image

Written from swap.ll and the ptxas 11.4.3 listing before the Blood emitter existed. It shares no code with it.
No GPU, driver or network. A pass does not show that a card accepts the file or that the timing is safe.
"""
import os, struct, subprocess, sys
from pathlib import Path

LANES, WARP, BANK, M32 = 64, 32, 0x140, 0xFFFFFFFF
FAR = 2 ** 25 - 1   # last block whose element index is a positive 32-bit number


class Bad(Exception):
    def __init__(self, rule, text): super().__init__(f"{rule}: {text}"); self.rule = rule


def need(ok, rule, text):
    if not ok: raise Bad(rule, text)


# --- LAYOUT -----------------------------------------------------------------------------------------------------------

def cstr(blob, at):
    end = blob.find(b"\0", at)
    need(0 <= at < len(blob) and end >= 0, "string", f"bad name offset {at:#x}")
    return blob[at:end].decode("ascii", "replace")


def attributes(blob):
    out, i = [], 0
    while i < len(blob):
        need(i + 4 <= len(blob), "info", "record header is cut off")
        fmt, tag, val = struct.unpack_from("<BBH", blob, i); i += 4
        need(fmt in (3, 4), "info", f"unknown record format {fmt}")
        if fmt == 4:
            need(i + val <= len(blob), "info", "record is cut off")
            out.append((tag, blob[i:i + val])); i += val
        else: out.append((tag, val))
    return out


def layout(b, name):
    """-> code, register count, attribute offsets, static shared bytes, barrier count"""
    need(len(b) >= 64, "header", "shorter than an ELF header")
    need(b[:16] == b"\x7fELF\2\1\1\x33\7" + bytes(7), "header", "not a 64-bit little-endian CUDA ELF, ABI 7")
    etype, machine, version, start, phoff, shoff, flags, ehs, phs, phn, shs, shn, shstr = struct.unpack_from("<2HI3QI6H", b, 16)
    need((etype, machine, version, start, flags) == (2, 190, 0x72, 0, 0x250525), "header", "not an sm_37 executable")
    need((ehs, phs, phn, shs, shn, shstr) == (64, 56, 3, 64, 10, 1), "header", "wrong table shapes")
    need(shoff % 8 == 0 and phoff == shoff + 640 and phoff + 168 == len(b), "header", "tables are not the end of the file")
    raw = [struct.unpack_from("<2I4Q2I2Q", b, shoff + 64 * i) for i in range(shn)]
    need(not any(raw[0]), "section", "section 0 is not empty")
    names = b[raw[1][4]:raw[1][4] + raw[1][5]]
    text, info, const, shared = (p + name for p in (".text.", ".nv.info.", ".nv.constant0.", ".nv.shared."))
    # index -> name, type, flags, link, info, alignment, entry size
    want = {1: (".shstrtab", 3, 0, 0, 0, 1, 0), 2: (".strtab", 3, 0, 0, 0, 1, 0), 3: (".symtab", 2, 0, 2, 5, 8, 24),
            4: (".nv.info", 0x70000000, 0, 3, 0, 4, 0), 5: (info, 0x70000000, 0, 3, 8, 4, 0), 6: (".nv.rel.action", 0x7000000B, 0, 0, 0, 8, 8),
            7: (const, 1, 2, 0, 8, 4, 0), 8: (text, 1, None, 3, None, 64, 0), 9: (shared, 8, 3, 0, 8, 4, 0)}
    sec, end = {}, 64
    for i, w in want.items():
        s = raw[i]; n = cstr(names, s[0])
        need(n == w[0], "section", f"section {i} is {n}, not {w[0]}")
        got = (n, s[1], s[2] if i != 8 else None, s[6], s[7] if i != 8 else None, s[8], s[9])
        need(got == w and s[3] == 0, "section", f"{n} has the wrong type, flags, links or alignment")
        need(s[4] % s[8] == 0 and s[4] >= end and not any(b[end:s[4]]), "section", f"{n} is misplaced")
        size = 0 if s[1] == 8 else s[5]
        need(s[4] - end < s[8] or i == 3 and s[4] - end < 8, "section", f"gap before {n}")
        end = s[4] + size; need(end <= shoff, "section", f"{n} is out of bounds")
        sec[n] = (s[4], size, s[5], s[2], s[7])
    need(end == shoff, "section", "gap before the section table")
    data = lambda n: b[sec[n][0]:sec[n][0] + sec[n][1]]
    common = "\0.shstrtab\0.strtab\0.symtab\0.symtab_shndx\0.nv.info\0"
    need(data(".shstrtab").decode("latin1") == common + "\0".join([text, info, shared, const, ".nv.rel.action"]) + "\0", "string", "section names")
    need(data(".strtab").decode("latin1") == common + "\0".join([name, text, info, shared, "$__tile__20", const, "_param", ".nv.rel.action"]) + "\0", "string", "symbol names")

    # Shared memory takes no file bytes but its size has to reach the second loadable segment.
    first, last, tile = sec[const][0], sec[text][0] + sec[text][1], sec[shared][2]
    seg = [struct.unpack_from("<2I6Q", b, phoff + 56 * i) for i in range(3)]
    need(seg == [(6, 5, phoff, 0, 0, 168, 168, 8), (1, 5, first, 0, 0, last - first, last - first, 8), (1, 6, last, 0, 0, 0, tile, 8)],
         "segment", "segments do not cover exactly the table, the code and the shared memory")

    sy = data(".symtab"); need(len(sy) == 144, "symbol", "expected six symbols")
    syms = [struct.unpack_from("<I2BH2Q", sy, 24 * i) for i in range(6)]
    need(not any(syms[0]), "symbol", "symbol 0 is not empty")
    for i, n, k in ((1, text, 8), (2, shared, 9), (3, const, 7), (4, ".nv.rel.action", 6)):
        need(cstr(data(".strtab"), syms[i][0]) == n and syms[i][1:] == (3, 0, k, 0, 0), "symbol", f"symbol {i} does not name {n}")
    need(cstr(data(".strtab"), syms[5][0]) == name and syms[5][1:] == (0x12, 0x10, 8, 0, sec[text][1]), "symbol", "wrong entry symbol")

    flags, tinfo = sec[text][3], sec[text][4]
    regs, barriers = tinfo >> 24, flags >> 20
    need(tinfo & 0xFFFFFF == 5, "registers", "code does not point at the entry symbol")
    need(flags & 0xFFFFF == 6, "section", "code is not allocated and executable")
    need(attributes(data(".nv.info")) == [(t, struct.pack("<2I", 5, v)) for t, v in ((0x2F, regs), (0x23, 0), (0x12, 0), (0x11, 0))],
         "registers", "register count or stack size does not match the code section")
    a = attributes(data(info))
    need([t for t, _ in a] == [0x37, 0x0A, 0x19, 0x17, 0x17, 0x1B, 0x28, 0x1D, 0x1C], "info", f"records {[hex(t) for t, _ in a]}")
    v = [x for _, x in a]
    need(v[0] == struct.pack("<I", 0x72) and v[5] == 0xFF, "info", "API version or register limit")
    # Two global pointers of 8 bytes. No other argument, no padding.
    need(v[1] == struct.pack("<I2H", 3, BANK, 16) and v[2] == 16, "parameter", "parameter block is not 16 bytes at c[0][0x140]")
    need(v[3:5] == [struct.pack("<I2HI", 0, i, 8 * i, 0x21F400) for i in (1, 0)], "parameter", "expected two 8-byte pointers")
    need(sec[const][1] == BANK + 16 and not any(data(const)), "parameter", "constant bank is not empty space for the arguments")
    rel = data(".nv.rel.action")
    rows = [(0, 2, 2, 8, 16, 10, 47, 34)] + [(k, 0, 8 * i, 8, 0, 0, 0, 0) for k in range(3) for i in range(8)] + [(0, 0, 0, 20, 44, 0, 0, 0)]
    need(rel == struct.pack("<Q", 0x4B) + b"".join(map(bytes, rows)), "relocation", "action table")
    code = data(text); need(code and len(code) % 64 == 0, "code", "code is not whole groups")
    need(all(len(x) == 4 for x in v[6:]), "info", "expected one offset per record")
    return code, regs, dict(zip(("shuffle", "ctaid", "exit"), (struct.unpack("<I", x)[0] for x in v[6:]))), tile, barriers


# --- MEANING ----------------------------------------------------------------------------------------------------------

D, A, K, R = 0xFF << 2, 0xFF << 10, 0x3FFF << 23, 0xFF << 42
OPS = {  # fixed bits: operand bits, listing, operation
    0x64C03C00001C0002: (D | K, "MOV R{d}, c[0x0][{k:#x}]", "mov"),
    0x86400000109C0002: (D, "S2R R{d}, SR_TID.X", "tid"),
    0x86400000129C0002: (D, "S2R R{d}, SR_CTAID.X", "ctaid"),
    0x74000000001FC002: (D | M32 << 23, "MOV32I R{d}, {i:#x}", "imm"),
    0x22000000001C0000: (D | A | M32 << 23, "LOP32I.XOR R{d}, R{a}, {i:#x}", "xor"),
    0xA1080000001C0001: (D | A | R | 0x3FFFF << 23, "IMAD R{d}, R{a}, {m:#x}, R{r}", "imad"),
    0x60C40800001C0002: (D | A | K, "ISCADD R{d}.CC, R{a}, c[0x0][{k:#x}], 0x2", "scadd"),
    0x93180000001C0002: (D | A | K | R, "IMAD.HI.X R{d}, R{a}, R{r}, c[0x0][{k:#x}]", "madhix"),
    0xC2400000001C0001: (D | A | 0x1F << 23, "SHL R{d}, R{a}, {s:#x}", "shl"),
    0xC4800000001C0000: (D | A, "LD.E R{d}, [R{a}]", "ld"),
    0xE4800000001C0000: (D | A, "ST.E [R{a}], R{d}", "st"),
    0x7AE00000001C0002: (D | A, "STS [R{a}], R{d}", "sts"),
    0x7A600000001C0002: (D | A, "LDS R{d}, [R{a}]", "lds"),
    0x8540DC00001C0002: (0, "BAR.SYNC 0x0", "bar"),
    0x78B803E7801C0002: (D | A | 0x1F << 23, "SHFL.BFLY PT, R{d}, R{a}, {s:#x}, 0x1f", "shfl"),
    0x18000000001C003C: (0, "EXIT", "exit"),
    0x12007FFFFC1C003C: (0, "BRA {pc:#x}", "spin"),
    0x85800000001C3C02: (0, "NOP", "nop"),
}


def decode(code):
    """-> [(offset, operation, fields, listing)]. Every bit outside a known operand must match exactly."""
    out = []
    for at in range(0, len(code), 8):
        w, = struct.unpack_from("<Q", code, at)
        if at % 64 == 0:
            need(w >> 58 == 2 and w & 3 == 0, "control", f"word at {at:#x} is not a control word: {w:#018x}")
            continue
        hit = [(o, *v) for o, v in OPS.items() if w & ~v[0] == o]
        need(len(hit) == 1, "opcode", f"unknown instruction {w:#018x} at {at:#x}")
        f = dict(d=w >> 2 & 255, a=w >> 10 & 255, r=w >> 42 & 255, i=w >> 23 & M32, m=w >> 23 & 0x3FFFF, s=w >> 23 & 31, k=(w >> 23 & 0x3FFF) * 4, pc=at)
        reg = {k: "Z" if f[k] == 255 else f[k] for k in "dar"}
        out.append((at, hit[0][3], f, hit[0][2].format(**{**f, **reg})))
    return out


def fields(code):
    """The seven schedule bytes of each group, with the offset they belong to."""
    return {at + 8 * (i + 1): struct.unpack_from("<Q", code, at)[0] >> 2 + 8 * i & 255 for at in range(0, len(code), 64) for i in range(7)}


signed = lambda x: x - (1 << 32) if x >> 31 else x


def run_block(prog, block, lanes, cb, mem, tile):
    """Run every lane of one block in step. -> stores. Shared memory remembers who wrote a word and before which barrier."""
    r, carry = [{255: 0} for _ in range(lanes)], [None] * lanes
    shared, phase, stored = {}, 0, {}
    for at, op, f, _ in prog:
        def reg(t, n): need(n in r[t], "undefined", f"R{n} is read before it is written, at {at:#x}"); return r[t][n]
        def con(k): need(k in cb, "parameter", f"reads c[0][{k:#x}], which holds no argument, at {at:#x}"); return cb[k]
        def wide(t): return reg(t, f["a"]) | reg(t, f["a"] + 1) << 32
        def cell(t):
            x = reg(t, f["a"]); need(x % 4 == 0 and x + 4 <= tile, "shared", f"lane {t} uses shared byte {x} of {tile} at {at:#x}"); return x
        out = [None] * lanes
        if op == "bar": phase += 1
        for t in range(lanes):
            if op == "mov": out[t] = con(f["k"])
            elif op == "tid": out[t] = t
            elif op == "ctaid": out[t] = block
            elif op == "imm": out[t] = f["i"]
            elif op == "xor": out[t] = reg(t, f["a"]) ^ f["i"]
            elif op == "imad": out[t] = reg(t, f["a"]) * f["m"] + reg(t, f["r"])
            elif op == "shl": out[t] = reg(t, f["a"]) << f["s"]
            elif op == "scadd":
                v = (reg(t, f["a"]) << 2 & M32) + con(f["k"]); carry[t] = v >> 32; out[t] = v
            elif op == "madhix":
                need(carry[t] is not None, "undefined", f"carry is used before it is set, at {at:#x}")
                out[t] = (signed(reg(t, f["a"])) * signed(reg(t, f["r"])) >> 32) + con(f["k"]) + carry[t]
            elif op == "ld": need(wide(t) in mem, "address", f"lane {t} loads {wide(t):#x} at {at:#x}"); out[t] = mem[wide(t)]
            elif op == "st": need(wide(t) not in stored, "address", "stores twice to one place"); stored[wide(t)] = reg(t, f["d"])
            elif op == "sts":
                x = cell(t); need(x not in shared or shared[x][2] < phase, "race", f"two lanes write shared byte {x}"); shared[x] = (reg(t, f["d"]), t, phase)
            elif op == "lds":
                x = cell(t); need(x in shared, "shared", f"lane {t} reads shared byte {x}, which nobody wrote")
                v, who, when = shared[x]; need(who == t or when < phase, "race", f"lane {t} reads lane {who}'s value with no barrier between"); out[t] = v
            elif op == "shfl":
                peer = t & ~(WARP - 1) | (t ^ f["s"]) & WARP - 1
                need(peer < lanes, "shuffle", f"lane {t} asks for absent lane {peer}"); out[t] = reg(peer, f["a"])
        for t in range(lanes):
            if out[t] is not None and f["d"] != 255: r[t][f["d"]] = out[t] & M32
    return stored, r


def meaning(code, regs, marks, tile, barriers, mask, lanes=LANES, blocks=(0, 1, FAR)):
    prog = decode(code)
    exits = [at for at, op, _, _ in prog if op == "exit"]
    need(exits == [marks["exit"]], "exit", f"code exits at {exits}, metadata says {marks['exit']:#x}")
    live = [p for p in prog if p[0] <= exits[0]]
    need([p[1] for p in prog[len(live):]] == ["spin"] + ["nop"] * (len(prog) - len(live) - 1), "exit", "unexpected code after EXIT")
    need(all(fields(code)[at] for at, *_ in live), "control", "a live instruction has no schedule byte")
    for op, mark in (("ctaid", "ctaid"), ("shfl", "shuffle")):
        need([at for at, o, *_ in live if o == op] == [marks[mark]], "info", f"the {mark} record does not point at its instruction")
    need(barriers == len({0 for p in live if p[1] == "bar"}), "barrier", f"code uses barrier 0, the section declares {barriers}")
    top = max(f["d"] for _, op, f, _ in live if op not in ("st", "sts", "bar", "exit") and f["d"] != 255)
    need(regs == top + 1, "registers", f"code uses R0 to R{top}, metadata says {regs} registers")
    # Low halves close to 2^32, so a lost carry sends an access to the wrong place.
    for src, dst in ((0x2_FFFF_FF80, 0x5_FFFF_FE80), (0x51_0000_2000, 0x64_0000_3000)):
        cb = {0x44: 0xDEAD}
        for off, v in ((0, src), (8, dst)): cb[BANK + off], cb[BANK + off + 4] = v & M32, v >> 32
        got = {}
        for b in blocks:
            # Every element of both blocks holds a different value, and none is an index.
            window = range(LANES * b, LANES * (b + 1))
            mem = {src + 4 * i: 0x5A000000 + (i * 2654435761 & 0xFFFFFF) for i in window}
            need(len(set(mem.values())) == LANES, "checker", "sentinels repeat")
            stored, r = run_block(live, b, lanes, cb, mem, tile)
            need(all(x.get(1) == cb[0x44] for x in r), "registers", "R1 does not hold the stack pointer")
            want = {dst + 4 * i: mem[src + 4 * (i ^ mask)] for i in window if i - LANES * b < lanes}
            need(stored == want, "result", f"block {b} stored the wrong values")
            need(not set(stored) & set(got), "result", "blocks overlap"); got.update(stored)
    return got


def check(b, name, mask, **launch):
    return meaning(*layout(b, name), mask, **launch)


# --- BYTES, damage and the command line contract ------------------------------------------------------------------------

def same(got, ref):
    if got == ref: return
    i = next((i for i, (x, y) in enumerate(zip(got, ref)) if x != y), min(len(got), len(ref)))
    raise Bad("bytes", f"{len(got)} bytes, reference has {len(ref)}. First difference at file offset {i:#x}")


def damage(b):
    sh, = struct.unpack_from("<Q", b, 40)
    at = lambda i, k=24: struct.unpack_from("<Q", b, sh + 64 * i + k)[0]
    sym, ginfo, info, rel, code, ph = at(3), at(4), at(5), at(6), at(8), sh + 640
    def put(o, fmt, v): c = bytearray(b); struct.pack_into(fmt, c, o, v); return bytes(c)
    def word(o): return struct.unpack_from("<Q", b, code + o)[0]
    def fld(o, shift, width, v): return put(code + o, "<Q", word(o) & ~((1 << width) - 1 << shift) | v << shift)
    def swap(o, p): c = bytearray(put(code + o, "<Q", word(p))); struct.pack_into("<Q", c, code + p, word(o)); return bytes(c)
    def tile(n): c = bytearray(put(sh + 64 * 9 + 32, "<Q", n)); struct.pack_into("<Q", c, ph + 112 + 40, n); return bytes(c)
    def regs(n): c = bytearray(put(sh + 64 * 8 + 47, "<B", n)); struct.pack_into("<I", c, ginfo + 8, n); return bytes(c)
    nop = 0x85800000001C3C02
    return [
        ("block mask is 16", fld(0x28, 23, 32, 16), "result"),
        ("block mask leaves the block", fld(0x28, 23, 32, 64), "shared"),
        ("block stride is 32", fld(0x30, 23, 18, 32), "address"),
        ("block index and lane exchanged", put(code + 0x20, "<Q", 0x86400000109C0002), "info"),
        ("lane number replaced by the constant 4", fld(0x30, 42, 8, 11), "address"),
        ("input pointer read from the output slot", fld(0x38, 23, 14, 0x148 // 4), "address"),
        ("high half read past the arguments", fld(0x70, 23, 14, 0x150 // 4), "parameter"),
        ("high half multiplies the wrong register", fld(0x48, 42, 8, 9), "undefined"),
        ("wrong stride for the high half", fld(0x18, 23, 32, 0x40000000), "address"),
        ("store address shifted by 1", fld(0x58, 23, 5, 1), "shared"),
        ("load address shifted by 3", fld(0x60, 23, 5, 3), "shared"),
        ("every lane stores to one place", fld(0x58, 10, 8, 0xFF), "race"),
        ("no barrier", put(code + 0x88, "<Q", nop), "barrier"),
        ("barrier after the load", swap(0x88, 0x90), "race"),
        ("barrier before the store", swap(0x78, 0x88), "race"),
        ("barrier number is 1", put(code + 0x88, "<Q", word(0x88) ^ 1 << 23), "opcode"),
        ("shuffle partner is lane xor 2", fld(0x98, 23, 5, 2), "result"),
        ("shuffle mode is up", put(code + 0x98, "<Q", word(0x98) ^ 4 << 32), "opcode"),
        ("shuffle limit is 15", put(code + 0x98, "<Q", word(0x98) ^ 1 << 41), "opcode"),
        ("shuffle reads R4", fld(0x98, 10, 8, 4), "result"),
        ("stores the value before the shuffle", fld(0xA0, 2, 8, 6), "result"),
        ("stores through the loaded value", fld(0xA0, 10, 8, 2), "result"),
        ("destination above the register count", fld(0x90, 2, 8, 12), "registers"),
        ("exit replaced", put(code + 0xA8, "<Q", nop), "exit"),
        ("control word marker", put(code + 0x40, "<Q", word(0x40) ^ 1 << 58), "control"),
        ("live instruction without a schedule byte", put(code + 0x80, "<Q", word(0x80) & ~(0xFF << 10)), "control"),
        ("252 shared bytes", tile(252), "shared"),
        ("no shared bytes", tile(0), "shared"),
        ("shared size only in the section", put(sh + 64 * 9 + 32, "<Q", 512), "segment"),
        ("shared section has file bytes", put(sh + 64 * 9 + 4, "<I", 1), "section"),
        ("shared section is read only", put(sh + 64 * 9 + 8, "<Q", 2), "section"),
        ("shared symbol points at the code", put(sym + 48 + 6, "<H", 8), "symbol"),
        ("no barrier declared", put(sh + 64 * 8 + 8, "<Q", 6), "barrier"),
        ("two barriers declared", put(sh + 64 * 8 + 8, "<Q", 0x200006), "barrier"),
        ("nine registers", regs(9), "registers"),
        ("register count 9 in the code section only", put(sh + 64 * 8 + 47, "<B", 9), "registers"),
        ("shuffle offset record", put(info + 0x44, "<I", 0x90), "info"),
        ("block index offset record", put(info + 0x4C, "<I", 0x10), "info"),
        ("exit offset record", put(info + 0x50, "<I", 0xA0), "exit"),
        ("parameter block of 32 bytes", put(info + 0x12, "<H", 32), "parameter"),
        ("second pointer at offset 4", put(info + 0x22, "<H", 4), "parameter"),
        ("relocation rule", put(rel + 15, "<B", 33), "relocation"),
        ("sm_35", put(48, "<I", 0x230523), "header"),
        ("cut short", b[:-1], "header"), ("one byte longer", b + b"\n", "header"), ("empty", b"", "header"),
    ]


def rule_of(f, *a, **k):
    try: f(*a, **k)
    except Bad as e: return e.rule
    return None


def selftest(path):
    ref, failed = path.read_bytes(), []
    got = check(ref, "swap", 33)
    print(f"reference: valid, {len(got)} stores in 3 blocks equal in[i ^ 33]")
    sass = [l.split("*/", 1)[1].split(";")[0].strip() for l in path.with_suffix(".sass").read_text().splitlines() if l.strip().startswith("/*00")]
    if [t for *_, t in decode(layout(ref, "swap")[0])] != sass: failed.append("decoder disagrees with cuobjdump")
    for label, bad, rule in damage(ref):
        r = rule_of(check, bad, "swap", 33)
        if r != rule: failed.append(f"{label}: expected {rule}, got {r}")
        if rule_of(same, bad, ref) != "bytes": failed.append(f"{label}: byte comparison missed it")
    for label, launch, rule in (("63 lanes", dict(lanes=63), "shared"), ("32 lanes", dict(lanes=32), "shared"), ("1 lane", dict(lanes=1), "shared"), ("65 lanes", dict(lanes=65), "address"), ("128 lanes", dict(lanes=128), "address")):
        r = rule_of(check, ref, "swap", 33, **launch)
        if r != rule: failed.append(f"launch with {label}: expected {rule}, got {r}")
    # The same function with every lane renamed by xor 32. Only the schedule or the bytes can tell it apart.
    c = bytearray(ref); c[0x4C0 + 0x30:0x4C0 + 0x38] = struct.pack("<Q", 0xA1081000201C0001)
    if rule_of(check, bytes(c), "swap", 33): failed.append("the renamed but equivalent program is refused")
    for mask in [m for m in range(64) if m != 33]:
        if rule_of(check, ref, "swap", mask) != "result": failed.append(f"passes as mask {mask}")
    far = (2, 77, 2 ** 24, 2 ** 24 + 1)
    if rule_of(check, ref, "swap", 33, blocks=far): failed.append("fails for far blocks")
    if not rule_of(check, ref, "swap", 33, blocks=(2 ** 25,)): failed.append("block 2^25 overflows the signed index but passes")
    total, missed = 0, {}
    code = struct.unpack_from("<Q", ref, struct.unpack_from("<Q", ref, 40)[0] + 64 * 8 + 24)[0]
    for i in range(8 * len(ref)):
        c = bytearray(ref); c[i // 8] ^= 1 << i % 8; total += 1
        if rule_of(check, bytes(c), "swap", 33): continue
        o = i // 8 - code; where = f"control word {o & ~63:#x}" if 0 <= o < 192 and o % 64 < 8 else f"code {o & ~7:#x}" if 0 <= o < 192 else f"file {i // 8:#x}"
        missed.setdefault(where, []).append(i % 64 if where.startswith("co") else i % 8)
    print(f"deliberate mistakes: {len(damage(ref))}, launch widths: 5, other masks: 63")
    print(f"single flipped bits: {total}, caught without a reference: {total - sum(map(len, missed.values()))}, only by the bytes: { {k: len(v) if len(v) > 9 else v for k, v in missed.items()} }")
    return failed


def nvidia_masked():
    """bwrap arguments that hide NVIDIA's libraries and programs where distributions usually keep them."""
    args = []
    for top in ("/usr/lib", "/usr/lib64", "/usr/lib32", "/usr/local/lib", "/usr/bin"):
        if os.path.islink(top): continue
        for folder, _, names in os.walk(top):
            for name in names:
                path = os.path.join(folder, name)
                if name.startswith(("libcuda", "libnvidia", "libnvcuvid", "nvidia-")) and not os.path.islink(path): args += ["--ro-bind", "/dev/null", path]
    return args


def call(emit, *args):
    box = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", *nvidia_masked(), "--proc", "/proc", "--tmpfs", "/tmp", "--unshare-all", "--die-with-parent", "--clearenv"]
    p = subprocess.run([*box, str(emit), *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    return p.returncode, p.stdout


def contract(emit, ref):
    failed, ref = [], ref.read_bytes()
    rc, out = call(emit, "swap")
    r = f"status {rc}" if rc else rule_of(check, out, "swap", 33) or rule_of(same, out, ref)
    if r: failed.append(f"swap: {r}")
    if call(emit, "swap") != (rc, out): failed.append("two runs differ")
    for name, mask in (("fresh_name", 33), ("swap", 32), ("swap", 63), ("x" * 63, 47)):
        rc, out = call(emit, name, "exchange", str(mask))
        r = f"status {rc}" if rc else rule_of(check, out, name, mask)
        if r: failed.append(f"{name} {mask}: {r}")
    bad = [[], [""], ["swaps"], ["SWAP"], ["swap", "exchange"], ["swap", "exchange", "33", "x"], ["swap", "Exchange", "33"], ["_", "exchange", "33"], ["_param", "exchange", "33"],
           ["A", "exchange", "33"], ["x" * 64, "exchange", "33"], *(["swap", "exchange", m] for m in ("", "0", "31", "64", "-1", "+33", "033", "33 ", "0x21", "4294967329", "18446744073709551649"))]
    for args in bad:
        rc, out = call(emit, *args)
        if rc != 2 or out: failed.append(f"{args}: status {rc}, {len(out)} bytes, expected 2 and none")
    print(f"emitter: swap and 4 other images, {len(bad)} refused requests")
    return failed


def main(a):
    if len(a) == 4 and a[0] == "file": failed = [r] if (r := rule_of(check, Path(a[1]).read_bytes(), a[2], int(a[3]))) else []
    elif len(a) == 3 and a[0] == "same": failed = [r] if (r := rule_of(same, Path(a[1]).read_bytes(), Path(a[2]).read_bytes())) else []
    elif len(a) == 2 and a[0] == "selftest": failed = selftest(Path(a[1]))
    elif len(a) == 3 and a[0] == "emit": failed = contract(Path(a[1]).resolve(), Path(a[2]))
    else: print(__doc__); return 2
    for f in failed: print("FAILED", f)
    print(a[0], "FAILED" if failed else "passed"); return bool(failed)


if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
