#!/usr/bin/env python3
"""Deliberate mistakes that check.py must refuse, each for the expected reason.

  mutants.py write DIR    wrong kernels as PTX, from the two fixtures. cuda.sh then assembles and lists them
  mutants.py judge DIR    check them, plus damaged copies of the two reference images and listings in DIR, plus mistakes in
                          the checker's own additions and in its frozen inputs
"""
import contextlib, io, re, struct, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cases, check, expected

HERE = Path(__file__).resolve().parent


def sums(order):
    """Replace the additions. `order` lists (target, left, right) per step, with pK a panel and s, t, u, w partial sums."""
    def edit(t):
        lines = [l for l in t.splitlines() if "add.rn.f32" not in l]
        at = next(i for i, l in enumerate(lines) if "st.global" in l)
        lines[at:at] = [f"    add.rn.f32 %{d}_{j}, %{a}_{j}, %{b}_{j};" for d, a, b in order for j in range(4)]
        t = "\n".join(lines) + "\n"
        return t.replace("%s<4>", "%s_<4>, %t_<4>, %u_<4>, %w_<4>").replace("{%s0, %s1, %s2, %s3}", "{%s_0, %s_1, %s_2, %s_3}")
    return edit


def swap(old, new):
    def edit(t):
        assert old in t, old
        return t.replace(old, new)
    return edit


chain = lambda ks: [("s", f"p{ks[0]}", f"p{ks[1]}")] + [("s", "s", f"p{k}") for k in ks[2:]]
RESULT = "floats differ in the result"
PTX = [  # label, panels, edit, expected complaint
    ("control", 8, sums(chain(range(8))), None),   # the rewritten additions in the right order must still pass
    ("descending", 8, sums(chain(range(7, -1, -1))), RESULT),
    ("pairwise", 8, sums([("s", "p0", "p1"), ("t", "p2", "p3"), ("u", "p4", "p5"), ("w", "p6", "p7"), ("s", "s", "t"), ("u", "u", "w"), ("s", "s", "u")]), RESULT),
    ("last_two_exchanged", 8, sums(chain([0, 1, 2, 3, 4, 5, 7, 6])), RESULT),
    ("first_two_last", 8, sums(chain([2, 3, 4, 5, 6, 7, 0, 1])), RESULT),
    ("seven_panels", 8, sums(chain(range(7))), RESULT),
    ("flush", 8, swap("add.rn.f32", "add.rn.ftz.f32"), RESULT),
    ("no_bound", 8, lambda t: re.sub(r".*%rest.*\n", "", t), "reads a guard"),
    ("bound_846", 8, swap("%r3, 845", "%r3, 846"), "reads a guard"),
    ("bound_844", 8, swap("%r3, 845", "%r3, 844"), RESULT),
    ("bound_inclusive", 8, swap("setp.ge.u32", "setp.gt.u32"), "reads a guard"),
    ("one_vector_off", 8, swap("[%a4+40560]", "[%a4+40576]"), RESULT),
    ("lanes_exchanged", 8, swap("{%s0, %s1,", "{%s1, %s0,"), RESULT),
    ("writes_input", 8, swap("st.global.v4.f32 [%a5]", "st.global.v4.f32 [%a4]"), "floats differ in the input"),
    ("stores_one_late", 8, swap("[%a5]", "[%a5+16]"), "a guard beside"),
    ("stores_one_late", 2, swap("[%a5]", "[%a5+16]"), "a guard beside"),
    ("blocks_of_128", 2, swap("%r1, 256", "%r1, 128"), "is written twice"),
    ("one_panel_twice", 2, swap("[%a4+106496]", "[%a4]"), RESULT),
    ("panel_of_6655", 2, swap("[%a4+106496]", "[%a4+106480]"), RESULT),
    ("flush", 2, swap("add.rn.f32", "add.rn.ftz.f32"), RESULT),
]
PROGRAM = [  # changes to the decoded program, straight into the interpreter: what only running it can notice
    ("carry never set", 2, ("ISCADD R2.CC", "ISCADD R2"), "carry is read before it is set"),
    ("carry of the other pointer", 2, ("ISCADD R4.CC", "ISCADD R4"), "outside every allocation"),
    ("reads an unset register", 2, ("FADD R9, R9, R13", "FADD R9, R9, R19"), "read before it is written"),
    ("wrong parameter", 2, ("c[0x0][0x148]", "c[0x0][0x150]"), "holds nothing"),
    ("unaligned quad", 2, ("LD.E.128 R12", "LD.E.128 R13"), "does not start a register quad"),
    ("unknown modifier", 2, ("FADD R8,", "FADD.RZ R8,"), "unknown instruction"),
    ("loses the exit", 8, ("/*01b8*/                   EXIT", "/*01b8*/                   NOP"), "runs away"),
    ("stack pointer as a factor", 2, ("HI.X R3, R0, R5", "HI.X R3, R0, R1"), "outside every allocation"),
]
FTZ = 1 << 47


def damage(b, count):
    """Single changes to a reference image that only the ABI check can see."""
    sh, = struct.unpack_from("<Q", b, 40)
    off = lambda i: struct.unpack_from("<Q", b, sh + 64 * i + 24)[0]
    def put(at, fmt, v): c = bytearray(b); struct.pack_into(fmt, c, at, v); return bytes(c)
    info, meta = off(5), "launch metadata"
    blob = b[info:info + struct.unpack_from("<Q", b, sh + 64 * 5 + 32)[0]]
    req, exits, reads = (info + blob.index(k) + 4 for k in (b"\x04\x10\x0c\0", b"\x04\x1c", b"\x04\x1d\x04\0"))
    return [
        ("block of 255", put(req, "<I", 255), meta), ("block height 2", put(req + 4, "<I", 2), meta),
        ("block rule missing", put(req - 3, "<B", 0x11), meta), ("wrong exit offset", put(exits, "<I", 8), meta),
        ("wrong block index offset", put(reads, "<I", 0x18), meta), ("32-byte parameters", put(info + 18, "<H", 32), meta),
        ("parameters at 0x100", put(info + 16, "<H", 0x100), meta), ("second pointer at 4", put(info + 34, "<H", 4), meta),
        ("pointer aligned to 1", put(info + 36, "<B", 0xF0), meta), ("wrong API version", put(info + 4, "<I", 0x73), meta),
        ("one register too few", put(sh + 64 * 8 + 47, "<B", b[sh + 64 * 8 + 47] - 1), "register count"),
        ("not a kernel", put(off(3) + 96 + 5, "<B", 0), "entry symbol"),
        ("another name", put(b.index(b"\0q8_panels") + 9, "<B", ord("x")), "entry symbol"),
        ("sm_35", put(48, "<I", 0x230523), "header"), ("cut short", b[:-1], "table"), ("one more byte", b + b"\0", "table"),
        ("text overlaps the table", put(sh + 64 * 8 + 32, "<Q", 1 << 20), "section bounds"),
        ("code flag missing", put(sh + 64 * 8 + 8, "<Q", 2), "code section"), ("empty", b"", "not a 64-bit"),
        ("constant bank not zero", put(off(7), "<B", 1), "constant bank"),
        ("segment ends early", put(len(b) - 112 + 32, "<Q", 64), "segments"),
        ("name is not text", put(off(1) + 1, "<B", 0xFF), "malformed"), ("header padding", put(9, "<B", 1), "outside the code section"),
        ("unread section", put(off(6), "<B", b[off(6)] ^ 1), "outside the code section"),
    ]


def words(b):
    """-> file offset of the code section, {offset: word}"""
    sh, = struct.unpack_from("<Q", b, 40); at, size = struct.unpack_from("<2Q", b, sh + 64 * 8 + 24)
    return at, {i: struct.unpack_from("<Q", b, at + i)[0] for i in range(0, size, 8)}


def code(b, sass):
    """Changed words, first in the image alone and then in both files. -> (label, image, listing, expected complaint)"""
    at, w = words(b)
    def image(new): c = bytearray(b); [struct.pack_into("<Q", c, at + i, v) for i, v in new.items()]; return bytes(c)
    def both(new):
        t = sass
        for i, v in new.items(): t = replace_nth(t, f"0x{w[i]:016x}", f"0x{v:016x}", list(w.values())[:i // 8].count(w[i]))
        return image(new), t
    adds = [i for i, v in w.items() if v >> 52 == 0xE2C and i % 64]; steer = [i for i, v in w.items() if i % 64 == 0 and v >> 58 == 2]
    yield "code zeroed", image(dict.fromkeys(w, 0)), sass, "stale listing"
    yield "every FADD flushes", image({i: w[i] | FTZ for i in adds}), sass, "stale listing"
    for i in w: yield f"word {i:#x}", image({i: w[i] ^ 1 << i * 7 // 8 % 64}), sass, "stale listing"
    for i in steer: yield f"control {i:#x} in both files", *both({i: w[i] ^ 0x10 << 2}), f"forged control word at {i:#x}"
    yield "group without a control word", *both({0: w[8]}), "no control word"
    yield "FADD flushes, text silent", *both({adds[0]: w[adds[0]] | FTZ}), "the listing says"
    new, t = both({adds[2]: w[adds[2]] | FTZ}); yield "one FADD flushes, listed", new, re.sub(rf"(/\*{adds[2]:04x}\*/ +FADD)", r"\1.FTZ", t), RESULT
    yield "FADD rounds to zero, text silent", *both({adds[0]: w[adds[0]] | 3 << 42}), "unknown instruction word"
    yield "words right, text lies", b, sass.replace("FADD R8", "FADD R9", 1), "the listing says"
    yield "listing lacks its last word", b, re.sub(r"\n[^\n]*(\n\t\t\.{10})", r"\1", sass), "the listing has"


def replace_nth(t, old, new, n):
    at = -1
    for _ in range(n + 1): at = t.index(old, at + 1)
    return t[:at] + new + t[at + len(old):]


# --- The checker's own arithmetic -----------------------------------------------------------------------------------------

REAL = check.fadd


def wrong(mode="RN", inputs=False, result=False, flush=check.flush, zero=lambda a, b, v: v):
    """An addition for the interpreter with a chosen mistake. The kernel's own flag is ignored."""
    def add(a, b, ftz):
        if inputs: a, b = flush(a), flush(b)
        v = zero(a, b, REAL(a, b, False, mode)); return flush(v) if result else v
    return add


def below(limit, sign=0x80000000): return lambda v: v & sign if v & 0x7FFFFFFF < limit else v


both = dict(inputs=True, result=True)
STRICT = {"RZ": wrong("RZ"), "RU": wrong("RU"), "RD": wrong("RD"), "RNA": wrong("RNA"), "flushes": wrong(**both), "flushes inputs": wrong(inputs=True),
          "flushes results": wrong(result=True), "drops the sign of zero": wrong(zero=lambda a, b, v: 0 if v == 0x80000000 else v),
          "stops at the largest finite": wrong(zero=lambda a, b, v: v - 1 if v & 0x7FFFFFFF == 0x7F800000 and max(a & 0x7FFFFFFF, b & 0x7FFFFFFF) < 0x7F800000 else v)}
FLUSHING = {"keeps subnormals": wrong(), "keeps input subnormals": wrong(result=True), "keeps result subnormals": wrong(inputs=True),
            "drops the sign": wrong(flush=below(0x00800000, 0), **both), "flushes the smallest normal": wrong(flush=below(0x00800001), **both),
            "keeps the largest subnormal": wrong(flush=below(0x007FFFFF), **both)}


def noticed(count, ftz, mistakes):
    """One addition of the kernel at a time makes the mistake, in one lane, on the input `edges`.
       -> additions where no result shows it, additions where none of the last block does, how many were tried"""
    part, want = next((p, w) for name, p, w in check.frozen(count, ftz) if name == "edges"); n = len(want) // 4
    v, want = struct.unpack(f"<{n * count}I", part), struct.unpack(f"<{n}I", want)
    last = (n // 4 - 1) // 256 * 1024; anywhere, tail = set(), set()
    tried = {(m, k, lane) for m in mistakes for k in range(1, count) for lane in range(4)
             if not (m == "keeps result subnormals" and k < count - 1)}   # the next addition flushes its input anyway
    for i in range(n):
        s = v[i]
        for k in range(1, count):
            right = REAL(s, v[i + k * n], ftz)
            for m, add in mistakes.items():
                x = add(s, v[i + k * n], ftz)
                if x == right: continue
                for j in range(k + 1, count): x = REAL(x, v[i + j * n], ftz)
                if x != want[i]: anywhere.add((m, k, i % 4)); tail |= {(m, k, i % 4)} if i >= last else set()
            s = right
        assert s == want[i]
    return sorted(tried - anywhere), sorted(tried - tail), len(tried)


def judge(d):
    failed, n = [], 0
    def mark(label, ok, got):
        nonlocal n; n += 1; print(f"{'ok ' if ok else 'BAD'} {label}: {got}")
        if not ok: failed.append(label)
    def expect(label, args, text, run=check.main):
        got = None
        try:
            with contextlib.redirect_stdout(io.StringIO()): run(*args) if run is not check.main else run(args)
        except check.Bad as e: got = str(e)
        mark(label, got is None if text is None else got is not None and text in got, got)
    def files(b, sass):
        (d / "edited.cubin").write_bytes(b); (d / "edited.sass").write_text(sass); return str(d / "edited.cubin"), str(d / "edited.sass")
    for label, count, _, text in PTX:
        f = d / f"m{count}_{label}"
        expect(f"{count} {label}", ["image", f"{f}.cubin", f"{f}.sass", str(count)], text)
        if label == "flush": expect(f"{count} {label}, as a flushing kernel", ["image", f"{f}.cubin", f"{f}.sass", str(count), "--flush"], None)
    for label, count, (old, new), text in PROGRAM:
        ref = d / f"q8_panels{count}"; t = ref.with_suffix(".sass").read_text(); assert old in t, old
        t = t.replace(old, new, 1)
        expect(f"{count} program: {label}", [check.listing(t, ref.name)[0], count, {}, False], text, check.check)
        expect(f"{count} listing: {label}", ["image", *files(ref.with_suffix(".cubin").read_bytes(), t), str(count)], "the listing says")
    for count in (2, 8):
        ref = d / f"q8_panels{count}"; b, sass = ref.with_suffix(".cubin").read_bytes(), ref.with_suffix(".sass").read_text()
        expect(f"{count} reference as a flushing kernel", ["image", f"{ref}.cubin", f"{ref}.sass", str(count), "--flush"], RESULT)
        for label, c, text in damage(b, count): expect(f"{count} image: {label}", ["image", *files(c, sass), str(count)], text)
        for label, c, t, text in code(b, sass): expect(f"{count} code: {label}", ["image", *files(c, t), str(count)], text)
        for ftz, mistakes, which in (False, STRICT, ref), (True, FLUSHING, d / f"m{count}_flush"):
            args = ["image", f"{which}.cubin", f"{which}.sass", str(count)] + ["--flush"] * ftz
            for label, add in mistakes.items():   # the interpreter makes the mistake, the expected sums do not
                check.fadd = add; expect(f"{count} interpreter {label}", args, RESULT); check.fadd = REAL
            hidden, short, tried = noticed(count, ftz, mistakes)
            mark(f"{count} each {'flushing' if ftz else 'strict'} addition, lane and mistake", not hidden, f"{tried - len(hidden)} of {tried} noticed, {tried - len(short)} in the last block alone, hidden {hidden}")
    real = expected.small, expected.plus, cases.STEPS[0]   # and the other way round
    args = ["image", str(d / "m8_flush.cubin"), str(d / "m8_flush.sass"), "8", "--flush"]; strict = ["image", str(d / "q8_panels8.cubin"), str(d / "q8_panels8.sass"), "8"]
    expected.small = lambda x: x; expect("8 expected sums never flush", args, "not the pinned one"); expected.small = real[0]
    expected.plus = lambda x, y, ftz: (real[1](y, x, ftz)[0] * (1 + 2**-23), False); expect("8 expected sums are off by a little", strict, "the two references disagree"); expected.plus = real[1]
    cases.STEPS[0] = ("another case", lambda m, e, gap, r: (e << 23, e - 24 << 23))
    expect("8 other inputs", strict, "not the pinned one"); cases.STEPS[0] = real[2]
    expect("8 as 2", ["image", str(d / "q8_panels8.cubin"), str(d / "q8_panels8.sass"), "2"], "sections")
    print(f"mutants: {n - len(failed)} of {n} judged as expected" + (f", WRONG: {failed}" if failed else ""))
    return bool(failed)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("write", "judge"):
        sys.exit("usage: mutants.py {write|judge} DIR")
    mode, d = sys.argv[1], Path(sys.argv[2])
    if mode == "write":
        for label, count, edit, _ in PTX: (d / f"m{count}_{label}.ptx").write_text(edit((HERE / f"q8_panels{count}.ptx").read_text()))
    else:
        try:
            sys.exit(judge(d))
        except check.Bad as error:
            sys.exit(f"BAD kernel controls: {error}")
