#!/usr/bin/env python3
"""Offline checker for sm_37 cubins of the form out[tid] = x[tid] OP (scale * float(q[tid])).

  check.py emit EMIT [ARGS...]     check a program against the command line contract and ptxas' bytes
  check.py file CUBIN NAME VARIANT check one file without any reference (VARIANT: dequant, offset, ...)
  check.py names SOURCE_DIR        compare a port of the emitter with ptxas for 63 other kernel names
  check.py selftest                damage good cubins and bad emitters on purpose; every rule must fire

Three independent layers. LAYOUT reads the ELF, the CUDA metadata and the parameter block. MEANING decodes
every instruction and runs it in a small interpreter against the formula. BYTES compares with ptxas 11.4.3.
The first two need no reference. Nothing here uses a GPU, a driver or the network.
"""
import ast, hashlib, os, random, shutil, struct, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import port   # a labelled stand-in, see its first lines
# name -> (signed weights, final add)
VARIANTS = {"dequant": (True, False), "offset": (True, True), "unsigned_weight": (False, False), "unsigned_offset": (False, True)}
PARAMS = [("q", 8, 4), ("scale", 4, 0), ("x", 8, 4), ("out", 8, 4)]   # name, size, address space tag (4 = global pointer)
BANK = 0x140                                                          # where sm_37 puts kernel parameters in c[0]
M32 = 0xFFFFFFFF


class Bad(Exception):
    def __init__(self, rule, text, line=0): super().__init__(f"{rule}: {text}"); self.rule, self.line = rule, line


FIRED = set()   # lines of the checks that have failed at least once, for the self-test


def need(ok, rule, text):
    if ok: return
    line = sys._getframe(1).f_lineno; FIRED.add(line)
    raise Bad(rule, text, line)


def param_layout():
    """C layout of the parameter block, worked out from the signature and not from the file."""
    at, out = 0, []
    for name, size, space in PARAMS:
        at = -(-at // size) * size
        out.append((name, at, size, space)); at += size
    return out, -(-at // 8) * 8


# --- LAYOUT -----------------------------------------------------------------------------------------------------------

def cstr(blob, at):
    need(at < len(blob), "string", f"name offset {at:#x} is outside the table")
    end = blob.find(b"\0", at)
    need(end >= 0, "string", "name is not terminated")
    return blob[at:end].decode("ascii", "replace")


def attributes(blob):
    """.nv.info is a list of (format, attribute, size or value) records."""
    out, i = [], 0
    while i < len(blob):
        need(i + 4 <= len(blob), "info", "record header is cut off")
        fmt, tag, val = struct.unpack_from("<BBH", blob, i); i += 4
        need(fmt in (1, 2, 3, 4), "info", f"unknown record format {fmt}")
        if fmt == 4:
            need(i + val <= len(blob), "info", "record is cut off")
            out.append((fmt, tag, blob[i:i + val])); i += val
        else: out.append((fmt, tag, val))
    return out


def layout(b, name):
    need(len(b) >= 64, "header", "file is shorter than an ELF header")
    h = struct.unpack_from("<4s5B7s2HI3QI6H", b)
    need(h[:7] == (b"\x7fELF", 2, 1, 1, 0x33, 7, bytes(7)), "header", "not a 64-bit little-endian CUDA ELF, ABI 7")
    _, _, _, _, _, _, _, etype, machine, version, start, phoff, shoff, flags, ehs, phs, phn, shs, shn, shstr = h
    need((etype, machine, version, start) == (2, 190, 0x72, 0), "header", "wrong type, machine, version or entry point")
    need(flags == 0x250525, "header", f"flags {flags:#x} are not 64-bit sm_37")
    need((ehs, phs, shs) == (64, 56, 64), "header", "wrong record sizes")
    need(shn == 9 and shoff % 8 == 0 and shoff + 64 * shn <= len(b), "header", "section table count or bounds")
    need(phn == 3 and phoff == shoff + 64 * shn and phoff + 56 * phn == len(b), "header", "segment table is not the end of the file")
    raw = [struct.unpack_from("<2I4Q2I2Q", b, shoff + 64 * i) for i in range(shn)]
    need(not any(raw[0]), "section", "section 0 is not empty")
    need(0 < shstr < shn, "section", "no name table")
    for i, s in enumerate(raw[1:], 1):
        need(s[4] >= 64 and s[4] + s[5] <= shoff, "section", f"section {i} is out of bounds")
        need(s[8] and s[4] % s[8] == 0, "section", f"section {i} is misaligned")
        need(s[3] == 0, "section", f"section {i} has an address")
    names = b[raw[shstr][4]:raw[shstr][4] + raw[shstr][5]]
    sec = {}
    for i, s in enumerate(raw[1:], 1):
        n = cstr(names, s[0]); need(n not in sec, "section", f"two sections named {n}")
        sec[n] = (i, *s)
    text, const, info = f".text.{name}", f".nv.constant0.{name}", f".nv.info.{name}"
    # name -> type, flags, alignment, entry size
    want = {".shstrtab": (3, 0, 1, 0), ".strtab": (3, 0, 1, 0), ".symtab": (2, 0, 8, 24), ".nv.info": (0x70000000, 0, 4, 0),
            info: (0x70000000, 0, 4, 0), ".nv.rel.action": (0x7000000B, 0, 8, 8), const: (1, 2, 4, 0), text: (1, 6, 64, 0)}
    need(set(sec) == set(want), "section", f"sections are {sorted(sec)}")
    for n, w in want.items():
        s = sec[n]; need((s[2], s[3], s[9], s[10]) == w, "section", f"{n} has the wrong type, flags, alignment or entry size")
    end = 64
    for n, s in sorted(sec.items(), key=lambda kv: kv[1][5]):
        need(s[5] >= end, "section", f"{n} overlaps the section before it")
        need(not any(b[end:s[5]]), "section", f"padding before {n} is not zero"); end = s[5] + s[6]
    need(not any(b[end:shoff]) and shoff - end < 8, "section", "gap before the section table")
    data = lambda n: b[sec[n][5]:sec[n][5] + sec[n][6]]
    for n in (".shstrtab", ".strtab"): need(data(n)[:1] == b"\0" and data(n)[-1:] == b"\0" and data(n)[-2:] != b"\0\0", "string", f"{n} has the wrong size")
    link = {".symtab": (sec[".strtab"][0], 4), ".nv.info": (sec[".symtab"][0], 0), info: (sec[".symtab"][0], sec[text][0]),
            const: (0, sec[text][0]), ".shstrtab": (0, 0), ".strtab": (0, 0), ".nv.rel.action": (0, 0)}
    for n, w in link.items(): need(sec[n][7:9] == w, "section", f"{n} links to {sec[n][7:9]}, not {w}")

    # Segments: the table itself, the constant bank with the code, and an empty writable one.
    seg = [struct.unpack_from("<2I6Q", b, phoff + 56 * i) for i in range(phn)]
    first, last = sec[const][5], sec[text][5] + sec[text][6]
    need(seg == [(6, 5, phoff, 0, 0, 168, 168, 8), (1, 5, first, 0, 0, last - first, last - first, 8), (1, 6, 0, 0, 0, 0, 0, 8)],
         "segment", "segments do not cover exactly the table, the constants and the code")

    # Symbols: one per loaded section, then the entry point.
    st, sy = data(".strtab"), data(".symtab")
    need(len(sy) == 120, "symbol", "expected five symbols")
    syms = [struct.unpack_from("<I2BH2Q", sy, 24 * i) for i in range(5)]
    need(not any(syms[0]), "symbol", "symbol 0 is not empty")
    for i, n in ((1, text), (2, const), (3, ".nv.rel.action")):
        need(cstr(st, syms[i][0]) == n and syms[i][1:] == (3, 0, sec[n][0], 0, 0), "symbol", f"symbol {i} does not name {n}")
    need(cstr(st, syms[4][0]) == name, "symbol", f"entry point is called {cstr(st, syms[4][0])!r}")
    need(syms[4][1:] == (0x12, 0x10, sec[text][0], 0, sec[text][6]), "symbol", "entry point is not a global kernel covering the code")

    # Per-kernel numbers the driver uses to set up a launch.
    regs = sec[text][8] >> 24
    need(sec[text][7] == sec[".symtab"][0] and sec[text][8] & 0xFFFFFF == 4, "registers", "code does not point at the entry symbol")
    need(attributes(data(".nv.info")) == [(4, t, struct.pack("<2I", 4, v)) for t, v in ((0x2F, regs), (0x23, 0), (0x12, 0), (0x11, 0))],
         "registers", "register count or stack size does not match the code section")
    params, size = param_layout()
    a = attributes(data(info))
    one = lambda t: [v for _, k, v in a if k == t]
    need(sorted((k, m) for m, k, _ in a) == [(0x0A, 4)] + [(0x17, 4)] * 4 + [(0x19, 3), (0x1B, 3), (0x1C, 4), (0x37, 4)], "info", "unexpected set of attributes or formats")
    need(one(0x37) == [struct.pack("<I", 0x72)], "info", "wrong CUDA API version")
    need(one(0x0A) == [struct.pack("<I2H", 2, BANK, size)], "parameter", f"parameter block is not {size} bytes at c[0][{BANK:#x}]")
    need(one(0x19) == [size], "parameter", "parameter block size disagrees")
    got = sorted(struct.unpack("<I2HI", v) for v in one(0x17) if len(v) == 12)
    exp = sorted((0, i, off, n << 18 | 0x1F << 12 | sp << 8) for i, (_, off, n, sp) in enumerate(params))
    need(got == exp, "parameter", f"parameters are {got}, expected {exp}")
    need(one(0x1B) == [0xFF], "info", "wrong register limit")
    need(sec[const][6] == BANK + size and not any(data(const)), "parameter", "constant bank is not empty space for exactly the parameters")

    relocation(data(".nv.rel.action"))
    code = data(text)
    need(len(code) and len(code) % 64 == 0, "code", "code is not whole 64-byte groups")
    need(len(one(0x1C)) == 1 and len(one(0x1C)[0]) == 4, "exit", "expected one exit offset")
    return code, regs, struct.unpack("<I", one(0x1C)[0])[0]


def relocation(blob):
    """How a loader patches each relocation type: kind, addend shift, then (from bit, length, to bit) twice."""
    need(len(blob) == 216 and blob[:8] == struct.pack("<Q", 0x4B), "relocation", "wrong table size or base type")
    rows = [tuple(blob[i:i + 8]) for i in range(8, 216, 8)]
    # (kind, shift, from, len, to, from2, len2, to2) as cuobjdump -elf lists them.
    need(rows[0] == (0, 2, 2, 8, 16, 10, 47, 34), "relocation", f"ABS55_16_34 is {rows[0]}")
    for kind in range(3):
        for i in range(8):
            need(rows[1 + 8 * kind + i] == (kind, 0, 8 * i, 8, 0, 0, 0, 0), "relocation", f"8-bit rule {kind}/{8 * i} is {rows[1 + 8 * kind + i]}")
    need(rows[25] == (0, 0, 0, 20, 44, 0, 0, 0), "relocation", f"ABS20_44 is {rows[25]}")


# --- MEANING ----------------------------------------------------------------------------------------------------------
# Bits 2-9 destination, 10-17 first source, 18-21 predicate, 23-30 second register or 23-36 constant word, 42-49 third.
D, A, B, C, R3 = 0xFF << 2, 0xFF << 10, 0xFF << 23, 0x3FFF << 23, 0xFF << 42
OPS = {  # fixed bits: (which bits are operands, listing, operation)
    0x64C03C00001C0002: (D | C, "MOV R{d}, {c}", "mov"),
    0x86400000109C0002: (D, "S2R R{d}, SR_TID.X", "tid"),
    0x74000000001FC002: (D | M32 << 23, "MOV32I R{d}, {i:#x}", "imm"),
    0x60840000001C0002: (D | A | C, "IADD R{d}.CC, R{a}, {c}", "add"),
    0x60804000001C0002: (D | A | C, "IADD.X R{d}, R{a}, {c}", "addx"),
    0x60C40800001C0002: (D | A | C, "ISCADD R{d}.CC, R{a}, {c}, 0x2", "scadd"),
    0x92100000001C0002: (D | A | C | R3, "IMAD.U32.U32.HI.X R{d}, R{a}, R{r}, {c}", "madhix"),
    0xC1800000001C0000: (D | A, "LD.E.S8 R{d}, [R{a}]", "lds8"),
    0xC0800000001C0000: (D | A, "LD.E.U8 R{d}, [R{a}]", "ldu8"),
    0xC4800000001C0000: (D | A, "LD.E R{d}, [R{a}]", "ld"),
    0xE5C00000001C9802: (D | B, "I2F.F32.S16 R{d}, R{b}", "i2fs"),
    0xE5C00000001C1802: (D | B, "I2F.F32.U16 R{d}, R{b}", "i2fu"),
    0x63400000001C0002: (D | A | C, "FMUL R{d}, R{a}, {c}", "fmulc"),
    0xE3400000001C0002: (D | A | B, "FMUL R{d}, R{a}, R{b}", "fmul"),
    0xE2C00000001C0002: (D | A | B, "FADD R{d}, R{a}, R{b}", "fadd"),
    0xE4800000001C0000: (D | A, "ST.E [R{a}], R{d}", "st"),
    0x18000000001C003C: (0, "EXIT", "exit"),
    0x12007FFFFC1C003C: (0, "BRA {pc:#x}", "spin"),
    0x85800000001C3C02: (0, "NOP", "nop"),
}


def decode(code):
    """-> [(offset, operation, fields, listing)]. Every bit that is not a known operand must match exactly."""
    out = []
    for at in range(0, len(code), 8):
        w, = struct.unpack_from("<Q", code, at)
        if at % 64 == 0:
            # Opcode in the top six bits, then seven 8-bit fields from bit 2 (envydis gk110.c agrees).
            need(w >> 58 == 2 and w & 3 == 0, "control", f"word at {at:#x} is not a control word: {w:#018x}")
            fields = [w >> 2 + 8 * i & 0xFF for i in range(7)]
            need(all(fields[i] or at + 8 * (i + 1) >= len(code) - 40 for i in range(7)), "control", f"no schedule for a live instruction in the group at {at:#x}")
            continue
        hit = [(o, *v) for o, v in OPS.items() if w & ~v[0] == o]
        need(len(hit) == 1, "opcode", f"unknown instruction {w:#018x} at {at:#x}")
        _, _, text, op = hit[0]
        f = dict(d=w >> 2 & 255, a=w >> 10 & 255, b=w >> 23 & 255, r=w >> 42 & 255, i=w >> 23 & M32, k=(w >> 23 & 0x3FFF) * 4, pc=at)
        reg = {k: "Z" if f[k] == 255 else f[k] for k in "dabr"}
        out.append((at, op, f, text.format(c=f"c[0x0][{f['k']:#x}]", i=f["i"], pc=at, **reg)))
    return out


f32 = lambda bits: struct.unpack("<f", struct.pack("<I", bits & M32))[0]
bits = lambda x: struct.unpack("<I", struct.pack("<f", x))[0]


def meaning(code, regs, exit_at, signed, add):
    prog = decode(code)
    exits = [at for at, op, _, _ in prog if op == "exit"]
    need(exits == [exit_at], "exit", f"code exits at {exits}, metadata says {exit_at:#x}")
    live = [p for p in prog if p[0] <= exit_at]
    need([p[1] for p in prog if p[0] > exit_at] == ["spin"] + ["nop"] * (len(prog) - len(live) - 1), "exit", "unexpected code after EXIT")
    writes = {"mov", "tid", "imm", "add", "addx", "scadd", "madhix", "lds8", "ldu8", "ld", "i2fs", "i2fu", "fmulc", "fmul", "fadd"}
    top = max(f["d"] for _, op, f, _ in live if op in writes and f["d"] != 255)
    need(regs == top + 1, "registers", f"code uses R0 to R{top}, metadata says {regs} registers")
    params, _ = param_layout()
    rnd = random.Random(1)
    # Low halves close to 2^32, so a lost carry sends an access to the wrong place.
    for base in ({"q": 0x7_FFFF_FFE0, "x": 0x2_FFFF_FF80, "out": 0x5_FFFF_FF80}, {"q": 0x1_0000_1001, "x": 0x3_0000_2000, "out": 0x4_0000_3000}):
        scale = bits(rnd.uniform(-3, 3))
        cb = {0x44: 0xDEAD}
        for name, off, size, _ in params:
            v = scale if name == "scale" else base[name]
            for j in range(0, size, 4): cb[BANK + off + j] = v >> 8 * j & M32
        # The card stops at thread 1023. The last three are impossible there, but the 64-bit address has to be right anyway.
        for t in (0, 1, 7, 31, 32, 33, 255, 1023, 0x40000000, 0x80000003, 0xFFFFFFFF):
            q, x = rnd.choice((0, 1, 127, 128, 255, rnd.randrange(256))), bits(rnd.uniform(-9, 9))
            weight = f32(bits(float(q - 256 if signed and q > 127 else q)))
            part = f32(bits(f32(scale) * weight))
            want = {base["out"] + 4 * t: bits(f32(x) + part if add else f32(x) * part)}
            r, got = run(live, t, cb, {base["q"] + t: (1, q), base["x"] + 4 * t: (4, x)})
            need(r.get(1) == cb[0x44], "registers", "R1 does not hold the stack pointer at the end")
            need(got == want, "result", f"thread {t} stored {got}, expected {want}")


def run(prog, tid, cb, mem):
    r, carry, stored = {255: 0}, None, {}
    def reg(n): need(n in r, "undefined", f"R{n} is read before it is written, at {at:#x}"); return r[n]
    def con(k): need(k in cb, "parameter", f"reads c[0][{k:#x}], which holds no parameter, at {at:#x}"); return cb[k]
    def load(n):
        a = reg(f["a"]) | reg(f["a"] + 1 if f["a"] < 255 else 255) << 32
        need(a in mem and mem[a][0] == n, "address", f"reads {n} bytes from {a:#x} at {at:#x}"); return mem[a][1]
    def flag(): need(carry is not None, "undefined", f"carry is used before it is set, at {at:#x}"); return carry
    for at, op, f, _ in prog:
        v = None
        if op == "mov": v = con(f["k"])
        elif op == "tid": v = tid
        elif op == "imm": v = f["i"]
        elif op in ("add", "scadd"): v = (reg(f["a"]) << (2 if op == "scadd" else 0) & M32) + con(f["k"]); carry = v >> 32
        elif op == "addx": v = reg(f["a"]) + con(f["k"]) + flag()
        elif op == "madhix": v = (reg(f["a"]) * reg(f["r"]) >> 32) + con(f["k"]) + flag()
        elif op == "ldu8": v = load(1)
        elif op == "lds8": v = load(1); v -= 256 * (v > 127)
        elif op == "ld": v = load(4)
        elif op == "i2fs": v = reg(f["b"]) & 0xFFFF; v = bits(float(v - 65536 * (v > 32767)))
        elif op == "i2fu": v = bits(float(reg(f["b"]) & 0xFFFF))
        elif op in ("fmul", "fadd", "fmulc"):
            a, b = f32(reg(f["a"])), f32(con(f["k"]) if op == "fmulc" else reg(f["b"]))
            try: v = bits(a + b if op == "fadd" else a * b)
            except OverflowError: v = 0x7F800000
        elif op == "st":
            a = reg(f["a"]) | reg(f["a"] + 1 if f["a"] < 255 else 255) << 32
            need(a not in stored, "address", "stores twice to one place"); stored[a] = reg(f["d"])
        if v is not None and f["d"] != 255: r[f["d"]] = v & M32
    return r, stored


def check(b, name, variant):
    code, regs, exit_at = layout(b, name)
    meaning(code, regs, exit_at, *VARIANTS[variant])


# --- BYTES and the command line contract --------------------------------------------------------------------------------

def reference(name): return (HERE / "refs" / f"{name}.cubin").read_bytes()


def where(b, i):
    """Name the place of byte i, so a difference reads as an instruction or a section."""
    try:
        shoff, = struct.unpack_from("<Q", b, 40)
        for k in range(1, 9):
            s = struct.unpack_from("<2I4Q2I2Q", b, shoff + 64 * k)
            if s[4] <= i < s[4] + s[5]:
                t = struct.unpack_from("<2I4Q2I2Q", b, shoff + 64); n = b[t[4] + s[0]:b.index(0, t[4] + s[0])].decode()
                if not n.startswith(".text"): return f"{n}+{i - s[4]:#x}"
                off = (i - s[4]) & ~7
                return f"control word at {off:#x}" if off % 64 == 0 else f"instruction at {off:#x}"
    except (struct.error, ValueError, UnicodeDecodeError): pass
    return f"file offset {i:#x}"


def same(got, ref):
    if got == ref: return
    i = next((i for i, (x, y) in enumerate(zip(got, ref)) if x != y), min(len(got), len(ref)))
    raise Bad("bytes", f"{len(got)} bytes, ptxas wrote {len(ref)}. First difference: {where(ref, i)}, file offset {i:#x}")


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
    """Run the emitter without network and with an empty /dev, so it cannot reach a GPU or another machine."""
    box = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", *nvidia_masked(), "--proc", "/proc", "--tmpfs", "/tmp", "--unshare-all", "--die-with-parent", "--clearenv"]
    p = subprocess.run([*box, *emit, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    return p.returncode, p.stdout


def contract(emit):
    """-> list of problems."""
    bad = []
    for name in VARIANTS:
        try:
            rc, out = call(emit, name)
            need(rc == 0, "contract", f"exit status {rc}")
            need(call(emit, name) == (rc, out), "contract", "two runs differ")
            check(out, name, name); same(out, reference(name))
        except Bad as e: bad.append((name, e))
    for args in (["unsupported"], ["DEQUANT"], ["dequan"], ["dequant "], [""], ["dequant", "offset"], []):
        rc, out = call(emit, *args)
        if rc != 2 or out: bad.append((repr(args), Bad("contract", f"exit status {rc} and {len(out)} bytes, expected 2 and none")))
    return bad


# --- SELFTEST ---------------------------------------------------------------------------------------------------------

def damage(b, name):
    """Single deliberate mistakes: (label, damaged file, rule that must notice it without a reference)."""
    code = 0x4C0 if len(b) == 2152 else 0x500
    sh, = struct.unpack_from("<Q", b, 40)
    info = struct.unpack_from("<Q", b, sh + 64 * 5 + 24)[0]
    rel = struct.unpack_from("<Q", b, sh + 64 * 6 + 24)[0]
    sym = struct.unpack_from("<Q", b, sh + 64 * 3 + 24)[0]
    def put(at, fmt, v): c = bytearray(b); struct.pack_into(fmt, c, at, v); return bytes(c)
    def field(off, shift, width, v):
        w, = struct.unpack_from("<Q", b, code + off)
        return put(code + off, "<Q", w & ~((1 << width) - 1 << shift) | v << shift)
    def cut(c, at, v): c = bytearray(c); struct.pack_into("<Q", c, at, v); return bytes(c)
    words = struct.unpack_from("<24Q", b, code)
    twice = bytearray(put(info + 96, "<I", 0x98)); struct.pack_into("<3Q", twice, code + 0x90, words[17], words[18], words[19])
    names = struct.unpack_from("<Q", b, sh + 64 * 2 + 24)[0] + b[struct.unpack_from("<Q", b, sh + 64 * 2 + 24)[0]:].index(name.encode() + b"\0")
    return [
        ("operand: address from R3 instead of R2", field(0x38, 10, 8, 3), "address"),
        ("operand: product reads R5 instead of R4", field(0x78, 23, 8, 5), "result"),
        ("operand: reads R6 before it is written", field(0x48, 10, 8, 6), "undefined"),
        ("operand: x pointer read from the q parameter", field(0x30, 23, 14, 0x140 // 4), "address"),
        ("operand: scale read from padding after it", field(0x70, 23, 14, 0x14C // 4), "parameter"),
        ("operand: constant past the parameters", field(0x70, 23, 14, 0x160 // 4), "parameter"),
        ("operand: high half without the carry chain", field(0x28, 23, 14, 0x148 // 4), "address"),
        ("operand: destination above the register count", field(0x68, 2, 8, 9), "registers"),
        ("opcode: predicate no longer always true", field(0x88, 18, 3, 0), "opcode"),
        ("opcode: signed and unsigned load swapped", put(code + 0x38, "<Q", struct.unpack_from("<Q", b, code + 0x38)[0] ^ 0x0100000000000000), "result"),
        ("control word: marker bits wrong", field(0x40, 58, 6, 3), "control"),
        ("control word: an instruction without a schedule", field(0x40, 2 + 8 * 3, 8, 0), "control"),
        ("relocation: 8-bit rule takes the wrong byte", put(rel + 8 * 3 + 2, "<B", 24), "relocation"),
        ("relocation: destination bit of ABS55_16_34", put(rel + 15, "<B", 33), "relocation"),
        ("relocation: destination bit of ABS20_44", put(rel + 212, "<B", 43), "relocation"),
        ("parameter: third parameter at 0x0c", put(info + 48 + 6 - 4, "<H", 0x0C), "parameter"),
        ("parameter: block starts at c[0][0x100]", put(info + 16, "<H", 0x100), "parameter"),
        ("parameter: scale declared as 8 bytes", put(info + 60 + 8, "<I", 0x21F000), "parameter"),
        ("exit offset off by one instruction", put(info + 96, "<I", 0x88), "exit"),
        ("register count 8 in the code section only", put(sh + 64 * 8 + 47, "<B", 8), "registers"),
        ("entry symbol is not marked as a kernel", put(sym + 96 + 5, "<B", 0), "symbol"),
        ("entry symbol has another name", put(names, "<B", ord("z")), "symbol"),
        ("operand: wrong stride for the high half", field(0x18, 23, 32, 8), "address"),
        ("operand: stack pointer goes to R3", field(0x08, 2, 8, 3), "registers"),
        ("operand: same place stored twice", twice, "address"),
        ("opcode: no exit where the metadata says", put(code + 0x90, "<Q", words[17]), "exit"),
        ("opcode: carry used before anything sets it", put(code + 0x20, "<Q", port.c0(0x64C03C00001C0002, 2, 0, 0x140)), "undefined"),
        ("code is not a whole number of groups", port.image(name, *VARIANTS[name], bytes(b[code:code + 184])), "code"),
        ("exit record holds two offsets", cut(put(info + 94, "<H", 8), sh + 64 * 5 + 32, 104), "exit"),
        ("symbol table has a sixth entry", cut(b, sh + 64 * 3 + 32, 144), "section"),
        ("symbol table has four entries", cut(b[:sym + 96] + bytes(24) + b[sym + 120:], sh + 64 * 3 + 32, 96), "symbol"),
        ("a store after the exit", put(code + 0xA0, "<Q", words[17]), "exit"),
        ("name table one byte short", put(sh + 64 + 32, "<Q", struct.unpack_from("<Q", b, sh + 64 + 32)[0] - 1), "string"),
        ("section starts 8 bytes early", put(sh + 64 * 8 + 24, "<Q", code - 8), "section"),
        ("code segment misses the last group", put(len(b) - 112 + 32, "<Q", struct.unpack_from("<Q", b, len(b) - 112 + 32)[0] - 64), "segment"),
        ("sm_35 instead of sm_37", put(48, "<I", 0x230523), "header"),
        ("file cut short", b[:-1], "header"), ("one extra byte", b + b"\n", "header"), ("empty file", b"", "header"),
        ("unknown metadata format", put(info, "<B", 9), "info"),
    ]


def selftest():
    failed = []
    for name in VARIANTS:
        ref = reference(name)
        check(ref, name, name)
        listing = [l.split("*/", 1)[1].split(";")[0].strip() for l in (HERE / "refs" / f"{name}.sass").read_text().splitlines() if l.strip().startswith("/*00")]
        mine = [t for *_, t in decode(layout(ref, name)[0])]
        if mine != listing: failed.append(f"{name}: decoder disagrees with cuobjdump: {[p for p in zip(mine, listing) if p[0] != p[1]][:3]}")
        for label, bad, rule in damage(ref, name):
            try: check(bad, name, name); got = None
            except Bad as e: got = e.rule
            if got != rule: failed.append(f"{name}: {label}: expected rule '{rule}', got {got}")
            try: same(bad, ref); failed.append(f"{name}: {label}: the byte comparison missed it")
            except Bad: pass
        for other in VARIANTS:
            if other != name:
                try: check(ref, name, other); failed.append(f"{name} passes as {other}")
                except Bad: pass
    # Every single bit, judged without the reference. What passes here is only caught by the byte comparison.
    print(f"deliberate mistakes: {len(damage(reference('dequant'), 'dequant'))} in each of 4 cubins")
    total, missed = 0, {}
    for name in VARIANTS:
        ref = reference(name)
        for i in range(len(ref) * 8):
            c = bytearray(ref); c[i // 8] ^= 1 << i % 8; total += 1
            try: check(bytes(c), name, name)
            except Bad: continue
            w = where(ref, i // 8); w = w.split(" at ")[0] if " at " in w else w.split("+")[0].replace(name, "NAME")
            missed[w] = missed.get(w, 0) + 1
    n = sum(missed.values())
    print(f"single flipped bits: {total}, caught without a reference: {total - n}, only by the byte comparison: {n} {missed}")

    # Every check outside the self-test must have failed for some damaged file, or it proves nothing.
    tree = ast.parse(Path(__file__).read_text())
    inside = [(f.lineno, f.end_lineno) for f in tree.body if isinstance(f, ast.FunctionDef) and f.name in ("selftest", "contract", "damage")]
    sites = {n.lineno: n.args[1].value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "need"
             and not any(x <= n.lineno <= y for x, y in inside)}
    dead = {l: r for l, r in sites.items() if l not in FIRED}
    print(f"checks: {len(sites)}, seen to fail: {len(sites) - len(dead)}" + (f", never: {[f'line {l} ({r})' for l, r in sorted(dead.items())]}" if dead else ""))
    if dead: failed.append(f"{len(dead)} checks were never seen to fail")

    # Emitters that break the command line contract.
    _tmp = Path.home() / ".cache/tmp"; _tmp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=_tmp, prefix="k80-checker.") as d:
        refs = HERE / "refs"
        head = '#!/bin/sh\ncase "$#:$1" in 1:dequant|1:offset|1:unsigned_weight|1:unsigned_offset) ;; *) exit 2;; esac\n'
        fakes = {
            "good": (head + f'exec cat "{refs}/$1.cubin"\n', None),
            "always the same cubin": (head + f'exec cat "{refs}/dequant.cubin"\n', "section"),
            "right code under the wrong name": (head + f'case $1 in offset) exec cat "{refs}/dequant.cubin";; *) exec cat "{refs}/$1.cubin";; esac\n', "section"),
            "succeeds for unknown names": (f'#!/bin/sh\n[ -f "{refs}/$1.cubin" ] && exec cat "{refs}/$1.cubin"\nexit 0\n', "contract"),
            "writes bytes for unknown names": (head.replace("exit 2", "echo no; exit 2") + f'exec cat "{refs}/$1.cubin"\n', "contract"),
            "adds a newline": (head + f'cat "{refs}/$1.cubin"; echo\n', "header"),
            "fails after writing": (head + f'cat "{refs}/$1.cubin"; exit 1\n', "contract"),
            "changes between runs": (head + f'cat "{refs}/$1.cubin"; date +%N\n', "contract"),
        }
        for label, (src, rule) in fakes.items():
            p = Path(d) / "emit"; p.write_text(src); p.chmod(0o700)
            got = {e.rule for _, e in contract([str(p)])}
            if (rule is None and got) or (rule is not None and rule not in got): failed.append(f"emitter that {label}: expected {rule}, got {got}")
    print(f"emitters: 1 good one accepted, {len(fakes) - 1} bad ones refused")
    return failed


def names(source):
    """The Python port of the emitter against ptxas for 63 names, one per possible length."""
    failed = []
    for line in (HERE / "port-source.sha256").read_text().splitlines():
        want, path = line.split(); f = Path(source) / Path(path).name
        if hashlib.sha256(f.read_bytes()).hexdigest() != want: failed.append(f"{f} changed since it was ported, so this says nothing about it")
    files = sorted((HERE / "names").glob("*.name"))
    for f in files:
        name, (signed, add) = f.read_text(), (c == "1" for c in f.stem.split("_")[1])
        ref = f.with_suffix(".cubin").read_bytes()
        variant = next(v for v, k in VARIANTS.items() if k == (signed, add))
        try: check(ref, name, variant)
        except Bad as e: failed.append(f"{name}: a good ptxas file is refused: {e}")
        try: same(port.image(name, signed, add), ref)
        except Bad as e: failed.append(f"{name}: {e}")
    print(f"names: {len(files)}, lengths 1 to {max(len(f.read_text()) for f in files)}. STAND-IN: a Python port was compared, not the Blood program")
    return failed


def main():
    a = sys.argv[1:]
    if a[:1] == ["names"] and len(a) == 2:
        failed = names(a[1])
        for f in failed: print("FAILED", f)
        print("names", "FAILED" if failed else "passed"); return bool(failed)
    if a[:1] == ["selftest"] and len(a) == 1:
        failed = selftest()
        for f in failed: print("FAILED", f)
        print("selftest", "FAILED" if failed else "passed"); return bool(failed)
    if a[:1] == ["file"] and len(a) == 4 and a[3] in VARIANTS:
        try: check(Path(a[1]).read_bytes(), a[2], a[3])
        except Bad as e: print("FAILED", e); return 1
        print("ok: layout and meaning. Not compared with ptxas."); return 0
    if a[:1] == ["emit"] and len(a) > 1:
        prog = shutil.which(a[1])
        if not prog: print("no such program:", a[1]); return 2
        bad = contract([str(Path(prog).resolve()), *a[2:]])
        for name, e in bad: print("FAILED", name, e)
        print("emitter", "FAILED" if bad else "passed: 4 kernels match ptxas 11.4.3 byte for byte, 7 bad calls refused"); return bool(bad)
    print(__doc__); return 2


if __name__ == "__main__": sys.exit(main())
