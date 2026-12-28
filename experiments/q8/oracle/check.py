#!/usr/bin/env python3
"""Offline check of a Q8 panel-sum cubin. No GPU, driver or network.

  check.py image CUBIN SASS COUNT           one image and cuobjdump's listing of it: words, ABI, every thread of the launch, controls
  check.py kernel CUBIN SASS ENTRY COUNT    the general CUDA kernel (part, y, fours, panels), launched with the same geometry
  check.py same LEFT RIGHT                  two files, byte for byte
  check.py pin [CUBIN COUNT]                print the lines of pins.py for a ptxas image, or for the inputs

Add --flush to compare with a sum that flushes subnormals, as -use_fast_math kernels do.

The ABI is read from the ELF here and shares no code with the Blood writer. `image` runs the words in the code section,
decoded by sm37.py, and refuses a listing that disagrees with them in any word or in the text. `kernel` runs cuobjdump's
text, after comparing every word it prints with the image. The interpreter adds in whole numbers, expected.py on the host's
floating point. Timing is not modelled: control words are compared with those ptxas chose for the same instructions.
"""
import hashlib, re, struct, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "validation")]
import pins, sm37
from cases import bits, corpora, f32
from expected import ordered
from panels import geometry, reference

M32, M64 = 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF
SHAPES = {2: (2048, 13, 2048), 8: (260, 13, 8192)}
GUARD = 4096
CANARY = struct.pack("<I", 0x7FBADBAD)   # a NaN, so a guard that reaches a sum also shows in the result
STACK = 0xFFFFDEAC   # large, so that using R1 as a factor by mistake changes an address


class Bad(Exception):
    pass


def need(ok, text):
    if not ok: raise Bad(text)


# --- ABI ----------------------------------------------------------------------------------------------------------------

def sections(b):
    """-> {name: (index, header)}, a reader for their bytes and one for names. Bounds are checked, meaning is not."""
    need(len(b) > 64 and b[:9] == b"\x7fELF\x02\x01\x01\x33\x07", "not a 64-bit CUDA ELF, ABI 7")
    shoff, = struct.unpack_from("<Q", b, 40); shs, shn, shstr = struct.unpack_from("<3H", b, 58)
    need(shs == 64 and shoff + 64 * shn <= len(b) and 0 < shstr < shn, "section or segment table")
    raw = [struct.unpack_from("<2I4Q2I2Q", b, shoff + 64 * i) for i in range(shn)]
    need(all(64 <= s[4] and s[4] + s[5] <= shoff and s[8] and s[4] % s[8] == 0 and s[3] == 0 for s in raw[1:]), "section bounds, alignment or address")
    text = lambda tab, at: b[raw[tab][4] + at:b.index(0, raw[tab][4] + at)].decode()
    sec = {text(shstr, s[0]): (i, s) for i, s in enumerate(raw) if i}; need(len(sec) == shn - 1, "two sections share a name")
    return sec, lambda n: b[sec[n][1][4]:][:sec[n][1][5]], text


def parsed(read, *args):
    try: return read(*args)
    except (ValueError, IndexError, struct.error) as e: raise Bad(f"malformed image: {e}")


def abi(b, name):
    """Check headers, sections, symbols and launch metadata. -> registers, code, block index reads and exits it declares"""
    sec, data, text = sections(b)
    etype, machine, version, start, phoff, shoff, flags, ehs, phs, phn, shs, shn, _ = struct.unpack_from("<2HI3QI6H", b, 16)
    need((etype, machine, version, start, flags) == (2, 190, 0x72, 0, 0x250525), "header is not an sm_37 executable from CUDA 11.4")
    need((ehs, phs, phn, shs, shn) == (64, 56, 3, 64, 9) and phoff == shoff + 576 and len(b) == phoff + 168, "section or segment table")
    code, bank, info = f".text.{name}", f".nv.constant0.{name}", f".nv.info.{name}"
    need(set(sec) == {".shstrtab", ".strtab", ".symtab", ".nv.info", info, ".nv.rel.action", bank, code}, f"sections {sorted(sec)}")
    at = {n: sec[n][0] for n in sec}
    need(sec[code][1][1:4] == (1, 6, 0) and sec[code][1][6] == at[".symtab"] and sec[code][1][8] == 64, "code section header")
    need(sec[bank][1][1:3] == (1, 2) and sec[bank][1][7] == at[code] and data(bank) == bytes(0x150), "constant bank is not 0x140 plus two pointers")
    syms = [struct.unpack_from("<I2BH2Q", data(".symtab"), 24 * i) for i in range(len(data(".symtab")) // 24)]
    need(len(syms) == 5 and text(at[".strtab"], syms[4][0]) == name and syms[4][1:] == (0x12, 0x10, at[code], 0, len(data(code))), "entry symbol")
    seg = [struct.unpack_from("<2I6Q", b, phoff + 56 * i) for i in range(3)]
    first, last = sec[bank][1][4], sec[code][1][4] + sec[code][1][5]
    need(seg == [(6, 5, phoff, 0, 0, 168, 168, 8), (1, 5, first, 0, 0, last - first, last - first, 8), (1, 6, 0, 0, 0, 0, 0, 8)], "segments")

    regs = sec[code][1][7] >> 24
    def records(blob):
        out, i = [], 0
        while i < len(blob):
            need(i + 4 <= len(blob), "metadata length")
            fmt, tag, val = struct.unpack_from("<2BH", blob, i); i += 4
            need(fmt in (3, 4), "metadata format")
            if fmt == 3:
                out.append((tag, val))
            else:
                need(val % 4 == 0 and i + val <= len(blob), "metadata length")
                out.append((tag, struct.unpack_from(f"<{val // 4}I", blob, i)))
                i += val
        return out
    need(sec[code][1][7] & 0xFFFFFF == 4 and records(data(".nv.info")) == [(0x2F, (4, regs)), (0x23, (4, 0)), (0x12, (4, 0)), (0x11, (4, 0))],
         "register count or stack")
    pointer = 8 << 18 | 0x1F << 12 | 4 << 8 | 4   # 8 bytes, constant bank, global memory, pointee aligned to 1 << 4
    meta = records(data(info)); reads, exits = ([v for tag, v in meta if tag == want] for want in (0x1D, 0x1C))
    need(len(reads) == len(exits) == 1 and sorted(meta, key=repr) == sorted([
        (0x37, (0x72,)), (0x0A, (2, 0x100140)), (0x19, 16), (0x17, (0, 1 | 8 << 16, pointer)), (0x17, (0, 0, pointer)),
        (0x1B, 0xFF), (0x1D, reads[0]), (0x1C, exits[0]), (0x10, (256, 1, 1))], key=repr), f"launch metadata {meta}")
    return regs, data(code), reads[0], exits[0]


# --- The words, and cuobjdump's listing of them ------------------------------------------------------------------------------

STEER = re.compile(r"\s+/\* 0x([0-9a-f]{16}) \*/")
LINE = re.compile(r"\s+/\*([0-9a-f]{4,})\*/\s+(?:@(!?)P(\d) )?([A-Z0-9_.]+)\s*([^;]*);\s+/\* 0x([0-9a-f]{16}) \*/")


def listing(text, name):
    """-> {offset: (predicate, wanted value, operation, operands)}, {offset: word}"""
    m = re.search(rf"Function : {re.escape(name)}\n\t\.headerflags [^\n]*\n(.*?)\n\t\t\.{{10}}", text, re.S)
    need(m and "code for sm_37\n" in text, f"no function {name} in the listing")
    prog, words = {}, {}
    for line in m[1].splitlines():
        at = 8 * len(words); c = at % 64 == 0 and STEER.fullmatch(line)
        if c: words[at] = int(c[1], 16); continue
        c = LINE.fullmatch(line); need(c and int(c[1], 16) == at, f"a line of the listing was not understood, at {at:#x}")
        words[at] = int(c[6], 16)
        prog[at] = (int(c[3]) if c[3] else None, not c[2], c[4], [a.strip() for a in c[5].split(",")] if c[5] else [])
    return prog, words


def decode(code):
    """-> {offset: instruction, or None if sm37.py does not know the word}, {offset: control word}"""
    need(code and len(code) % 64 == 0, "the code section is not whole groups of eight words")
    prog, steer = {}, {}
    for i, (w,) in enumerate(struct.iter_unpack("<Q", code)):
        at = 8 * i
        if at % 64 == 0 and sm37.control(w): steer[at] = w
        else: prog[at] = sm37.instruction(w, at)
    # ptxas starts one more group for the padding behind a full one, and gives it no control word. It must stay unreachable.
    for at in range(0, len(code), 64):
        padding = [prog.get(i) for i in range(at, at + 64, 8)] == [(None, True, "BRA", [hex(at)])] + [(None, True, "NOP", [])] * 7
        need(at in steer or padding and at > 0 and prog.get(at - 8) == (None, True, "EXIT", []), f"no control word at {at:#x}")
    return prog, steer


def agree(code, text, name):
    """The listing must print the words of this very image, and say what sm37.py says about every word that it knows."""
    told, printed = listing(text, name); words = dict(enumerate(v for v, in struct.iter_unpack("<Q", code)))
    need(len(printed) == len(words), f"the listing has {len(printed)} words, the code section {len(words)}")
    bad = [8 * i for i in words if words[i] != printed[8 * i]]
    need(not bad, f"stale listing: {len(bad)} of {len(words)} words are not those of the code section, first {bad[0] if bad else 0:#x}")
    prog, _ = decode(code); known = [i for i in prog if prog[i]]; need(prog.keys() == told.keys(), "the listing shows other words as controls")
    bad = [i for i in known if prog[i] != told[i]]
    need(not bad, f"the listing says {told[bad[0]] if bad else 0}, the word says {prog[bad[0]] if bad else 0}, at {bad[0] if bad else 0:#x}")
    return told, prog, len(known)


def pinned(b, name, ftz):
    """Control words are only known to be right for the exact instructions that ptxas chose them for."""
    known = pins.CODE.get((name, ftz)); got = parts(b, name)
    need(known, f"pins.py has no {name}{' that flushes' if ftz else ''}")
    need(got[0] == known[0], "instructions differ from the pinned ptxas code, so nothing vouches for the control words")
    bad = [64 * i for i, (g, k) in enumerate(zip(got[1], known[1])) if g != k]   # every group but the padding has one
    need(len(got[1]) == len(known[1]) and not bad, f"forged control word at {bad[0] if bad else 0:#x}")
    need(got[2] == known[2], "bytes outside the code section differ from the pinned ptxas image")


def parts(b, name):
    """-> digest of the instruction words, control words, digest of the image without its code section"""
    (_, h), = [s for n, s in sections(b)[0].items() if n == f".text.{name}"]; code = b[h[4]:h[4] + h[5]]; prog, steer = decode(code)
    return sha(b"".join(code[i:i + 8] for i in prog)), tuple(steer.values()), sha(b[:h[4]] + b[h[4] + h[5]:])


def sha(b): return hashlib.sha256(b).hexdigest()


# --- Running a program ----------------------------------------------------------------------------------------------------

def flush(v): return v & 0x80000000 if v & 0x7F800000 == 0 else v
def signed(v): return v - (v >> 31 << 32)


def fadd(a, b, ftz, mode="RN"):
    """binary32 sum of two bit patterns, in whole numbers of 2**-149. Kernels only use RN. mutants.py needs the wrong ones."""
    if ftz: a, b = flush(a), flush(b)
    ea, eb = a >> 23 & 255, b >> 23 & 255
    if ea == 255 or eb == 255:
        need(all(v & 0x7FFFFFFF <= 0x7F800000 for v in (a, b)) and (ea != eb or a == b), "a sum became NaN")
        return a if ea == 255 else b
    s = sum((-1 if v >> 31 else 1) * ((v & 0x7FFFFF) + (1 << 23 if e else 0) << max(e, 1) - 1) for v, e in ((a, ea), (b, eb)))
    if s == 0: return (a | b if mode == "RD" else a & b) & 0x80000000
    low = max(abs(s).bit_length() - 24, 0); v, rest = abs(s) >> low, abs(s) & (1 << low) - 1
    v += {"RN": 2 * rest + (v & 1) > 1 << low, "RNA": low > 0 and 2 * rest >= 1 << low, "RZ": False, "RU": rest and s > 0, "RD": rest and s < 0}[mode] and 1
    v += low << 23   # a carry out of the fraction lands in the exponent
    if v >= 0x7F800000: v = 0x7F800000 if mode in ("RN", "RNA", "RU" if s > 0 else "RD") else 0x7F7FFFFF
    v |= (s < 0) << 31
    return flush(v) if ftz else v


class Memory:
    """Named buffers with a guard on both sides. Guards can be touched, as on the card, and are inspected afterwards."""
    def __init__(self): self.maps, self.stores = [], {}
    def add(self, base, data):
        need(base % 16 == 0, "test address is not aligned")
        guard = CANARY * (GUARD // 4)
        self.maps.append((base - GUARD, bytearray(guard + data + guard)))
    def at(self, a):
        need(a % 16 == 0, f"128-bit access to {a:#x}")
        for base, data in self.maps:
            if base <= a < base + len(data): return data, a - base
        raise Bad(f"access to {a:#x}, outside every allocation")
    def load(self, a):
        data, i = self.at(a)
        need(GUARD <= i < len(data) - GUARD, f"reads a guard at {a:#x}")
        return struct.unpack_from("<4I", data, i)
    def store(self, a, v, block):
        data, i = self.at(a); struct.pack_into("<4I", data, i, *v)
        need(a not in self.stores, f"{a:#x} is written twice"); self.stores[a] = block


def thread(prog, cb, ctaid, tid, mem, tally):
    r, p, carry, pc, steps = {}, {7: True}, None, 8, 0
    def num(s):
        """Register, constant or literal as an unsigned 32-bit value."""
        if s == "RZ": return 0
        if s[0] == "R":
            need(int(s[1:]) in r, f"{s} is read before it is written, at {pc:#x}"); return r[int(s[1:])]
        if s.startswith("c[0x0]["):
            need(int(s[7:-1], 16) in cb, f"{s} holds nothing, at {pc:#x}"); return cb[int(s[7:-1], 16)]
        return int(s, 16) & M32
    def pred(s):
        n = 7 if s[-1] == "T" else int(s[-1])
        need(n in p, f"{s} is read before it is written, at {pc:#x}"); return p[n] != (s[0] == "!")
    def quad(s):
        need(re.fullmatch(r"R[0-9]{1,3}", s), f"{s} does not start a register quad")
        first = int(s[1:])
        need(first % 4 == 0 and first + 3 < 255, f"{s} does not start a register quad")
        return range(first, first + 4)
    def address(s):
        m = re.fullmatch(r"\[R(\d+)(?:\+(0x[0-9a-f]+))?\]", s); need(m and int(m[1]) % 2 == 0, f"address {s}")
        return (num("R" + m[1]) | num(f"R{int(m[1]) + 1}") << 32) + int(m[2] or "0", 16) & M64
    while True:
        while pc % 64 == 0 and pc not in prog: pc += 8   # control word
        need(pc in prog and steps < 5000, f"runs away at {pc:#x}"); steps += 1
        want, sense, op, x = prog[pc]
        go = want is None or pred(f"P{want}") == sense
        tally[op.split(".")[0]] = tally.get(op.split(".")[0], 0) + go
        at, pc = pc, pc + 8
        if not go: continue
        if op == "EXIT": return steps, r
        if op == "BRA": pc = int(x[0], 16); continue
        if op in ("TEXDEPBAR", "NOP"): continue
        cc = x[0].endswith(".CC"); d = x[0].removesuffix(".CC"); v = None
        if op.startswith("ST.E.128"): mem.store(address(x[0]), [num(f"R{i}") for i in quad(x[1])], ctaid); continue
        if op in ("LD.E.128", "LDG.E.128.T", "LDG.E.128.P"):
            r.update(zip(quad(d), mem.load(address(x[1])))); continue
        if op.startswith("ISETP."):
            _, cmp, *rest = op.split("."); a, b = num(x[2]), num(x[3])
            if rest[0] != "U32": a, b = signed(a), signed(b)
            t = {"GE": a >= b, "GT": a > b, "NE": a != b}[cmp]
            need(x[1] == "PT" and rest[-1] in ("AND", "OR"), f"{op} at {at:#x}")
            p[int(d[1])] = t and pred(x[4]) if rest[-1] == "AND" else t or pred(x[4]); continue
        if op == "PSETP.AND.AND": p[int(d[1])] = pred(x[2]) and pred(x[3]) and pred(x[4]); continue
        if op in ("MOV", "MOV32I"): v = num(x[1])
        elif op == "S2R": v = {"SR_TID.X": tid, "SR_CTAID.X": ctaid}[x[1]]
        elif op in ("FADD", "FADD.FTZ"): v = fadd(num(x[1]), num(x[2]), op.endswith("FTZ"))
        elif op in ("IADD", "IADD32I"): v = num(x[1]) + num(x[2])
        elif op == "ISUB": v = num(x[1]) + (num(x[2]) ^ M32) + 1
        elif op == "ISCADD": v = (num(x[1]) << int(x[3], 16) & M32) + num(x[2])
        elif op in ("IMAD", "IMAD.U32.U32"): v = (num(x[1]) * num(x[2]) & M32) + num(x[3])
        elif op in ("IADD.X", "IMAD.HI.X", "IMAD.U32.U32.HI.X"):
            need(carry is not None, f"carry is read before it is set, at {at:#x}")
            if op == "IADD.X": v = num(x[1]) + num(x[2]) + carry
            else:
                a, b = num(x[1]), num(x[2])
                v = (a * b if "U32" in op else signed(a) * signed(b)) // 2**32 + num(x[3]) + carry
        elif op == "SHL": v = num(x[1]) << int(x[2], 16)
        elif op == "SHR": v = signed(num(x[1])) >> int(x[2], 16)
        elif op == "SHF.L.U64": v = (num(x[1]) | num(x[3]) << 32) << int(x[2], 16) >> 32
        elif op == "LOP32I.AND": v = num(x[1]) & num(x[2])
        need(v is not None, f"unknown instruction {op} at {at:#x}")
        if cc: carry = v >> 32 & 1
        if d != "RZ": r[int(d[1:])] = v & M32


# --- Inputs, the launch and what must hold afterwards --------------------------------------------------------------------

def frozen(count, ftz):
    """-> [(name, input, expected result)], each equal to its pin"""
    fours = geometry(*SHAPES[count])[1]; out = []
    for name, part in corpora(count, fours):
        want, spilled = ordered(part, fours, count, ftz)
        if not ftz:   # validation/panels.py is a second opinion on every sum but finite overflow, where it stops
            n = fours * 4; calm = bytearray(part)
            for i in spilled:
                for k in range(count): struct.pack_into("<I", calm, 4 * (i + k * n), 0)
            other = reference(bytes(calm), fours, count)
            need(all(other[4 * i:4 * i + 4] == want[4 * i:4 * i + 4] for i in range(n) if i not in spilled), f"{name}: the two references disagree")
        need((sha(part), sha(want)) == (pins.INPUTS[count, name][0], pins.INPUTS[count, name][1 + ftz]), f"{name}: input or expected result is not the pinned one")
        out.append((name, part, want))
    return out


def launch(prog, count, extra, part, want):
    m, n, k = SHAPES[count]
    panels, fours, blocks, tail = geometry(m, n, k); need(panels == count, "geometry")
    # Both buffers cross a 4 GiB line, so a lost carry reaches the wrong place.
    p, y = 0x3_0000_0000 - len(part) // 2 // 16 * 16, 0x5_0000_0000 - len(want) // 2 // 16 * 16
    mem = Memory(); mem.add(p, part); mem.add(y, bytes(CANARY * (len(want) // 4)))
    cb = {0x28: 256, 0x34: blocks, 0x44: STACK, 0x140: p & M32, 0x144: p >> 32, 0x148: y & M32, 0x14C: y >> 32} | extra
    tally, steps, top = {}, [], 0
    for b in range(blocks):
        for t in range(256):
            s, r = thread(prog, cb, b, t, mem, tally)
            need(r.get(1) == STACK, "R1 does not hold the stack pointer at the end"); steps.append(s); top = max(top, *r)
    for (base, data), body in zip(mem.maps, (part, want)):
        for guard in (data[:GUARD], data[-GUARD:]): need(guard == CANARY * (GUARD // 4), f"a guard beside {base + GUARD:#x} changed")
        got = bytes(data[GUARD:-GUARD])
        if got != body:
            bad = [i for i in range(0, len(body), 4) if got[i:i + 4] != body[i:i + 4]]
            raise Bad(f"{len(bad)} of {len(body) // 4} floats differ in the {'input' if body is part else 'result'}, first {bad[0] // 4}")
    need(set(mem.stores) == set(range(y, y + len(want), 16)), "stores do not cover the result exactly")
    last = sum(b == blocks - 1 for b in mem.stores.values()); need(last == tail, f"last block wrote {last} vectors, not {tail}")
    live = [s for s in steps if s > min(steps)] or steps
    return dict(threads=len(steps), vectors=len(mem.stores), tail=last, per_vector=max(live), top=top, tally=tally)


def order_matters(count):
    """How many results a reversed, a pairwise and a double-precision sum get wrong on the first input."""
    fours = geometry(*SHAPES[count])[1]; n = fours * 4; _, part, want = frozen(count, False)[0]
    v = struct.unpack(f"<{n * count}f", part); want = struct.unpack(f"<{n}I", want); wrong = [0, 0, 0]; r32 = lambda x: f32(bits(x))
    for i in range(n):
        c = [v[i + k * n] for k in range(count)]
        back = c[-1]
        for x in c[-2::-1]: back = r32(back + x)
        pair = c[:]
        while len(pair) > 1: pair = [r32(a + b) for a, b in zip(pair[::2], pair[1::2])]
        for j, x in enumerate((back, pair[0], r32(sum(c[1:], c[0])))): wrong[j] += bits(x) != want[i]
    return wrong


def check(prog, count, extra, ftz):
    """Launch with every input. -> what the first launch counted, inputs passed"""
    out = []
    for name, part, want in frozen(count, ftz):
        try: out.append(launch(prog, count, extra, part, want))
        except Bad as e: raise Bad(f"{e}, input {name!r}")
    return out[0], len(out)


def report(label, prog, regs, out, inputs, known, control):
    live = [at for at, i in prog.items() if i[2] != "NOP"]
    mem = {k: v for k, v in out["tally"].items() if k in ("LD", "LDG", "ST", "LDL", "STL")}
    print(f"ok {label}: {out['threads']} threads wrote {out['vectors']} vectors, {out['tail']} in the last block, bits and guards intact, {inputs} inputs")
    print(f"   {len(live)} instructions, longest thread {out['per_vector']}, registers {regs}, accesses {mem}")
    print(f"   listing agrees with the image in every word, {known} of {len(prog)} instructions decoded here, control words {control}")


def main(a):
    ftz = "--flush" in a; a = [x for x in a if x != "--flush"]; mode, *a = a or [""]
    if mode == "same" and len(a) == 2:
        x, y = (Path(p).read_bytes() for p in a)
        need(x == y, f"{a[0]} and {a[1]} differ, first at {next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y))):#x}")
        print(f"ok same: {len(x)} bytes in {a[0]} and {a[1]}")
    elif mode == "image" and len(a) == 3 and a[2] in ("2", "8"):
        count = int(a[2]); name = f"q8_panels{count}"
        b = Path(a[0]).read_bytes(); regs, code, reads, exits = parsed(abi, b, name)
        _, prog, known = agree(code, Path(a[1]).read_text(), name)
        bad = [i for i in prog if not prog[i]]; need(not bad, f"unknown instruction word at {bad[0] if bad else 0:#x}")
        need(reads == tuple(at for at, i in prog.items() if i[2] == "S2R" and i[3][1] == "SR_CTAID.X") and
             exits == tuple(at for at, i in prog.items() if i[2] == "EXIT"), f"launch metadata points at {reads} and {exits}")
        out, inputs = check(prog, count, {}, ftz); need(out["top"] + 1 == regs, f"code uses R0 to R{out['top']}, metadata says {regs}")
        pinned(b, name, ftz)
        report(a[0], prog, regs, out, inputs, known, "as pinned")
        if not ftz and count == 8: print("   results that a reversed, pairwise or double sum gets wrong:", *order_matters(count))
    elif mode == "kernel" and len(a) == 4 and a[3] in ("2", "8"):
        count = int(a[3]); sec, data, _ = parsed(sections, Path(a[0]).read_bytes()); need(f".text.{a[2]}" in sec, f"no code for {a[2]}")
        prog, _, known = agree(data(f".text.{a[2]}"), Path(a[1]).read_text(), a[2])
        out, inputs = check(prog, count, {0x150: geometry(*SHAPES[count])[1], 0x154: count}, ftz)
        report(f"{a[0]} {a[2]}", prog, out["top"] + 1, out, inputs, known, "not judged")
    elif mode == "pin" and len(a) == 2 and a[1] in ("2", "8"):
        name = f"q8_panels{a[1]}"; b = Path(a[0]).read_bytes(); parsed(abi, b, name); digest, control, frame = parts(b, name)
        print(f'    ("{name}", {ftz}): ("{digest}",\n        ({", ".join(f"{w:#018x}" for w in control)}),\n        "{frame}"),')
    elif mode == "pin" and not a:
        for count in SHAPES:
            fours = geometry(*SHAPES[count])[1]
            for name, part in corpora(count, fours):
                print(f'    ({count}, "{name}"): ("{sha(part)}",\n        "{sha(ordered(part, fours, count, False)[0])}",\n        "{sha(ordered(part, fours, count, True)[0])}"),')
    else:
        print(__doc__); return 2
    return 0


if __name__ == "__main__":
    try: sys.exit(main(sys.argv[1:]))
    except Bad as e: print("FAILED", " ".join(sys.argv[1:]), "-", e); sys.exit(1)
