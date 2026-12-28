#!/usr/bin/env python3
"""Red controls: take one check out of a copy of the package, and the test made for it has to fail.

  controls.py PACKAGE_COPY      needs `blood` on PATH. Every file is restored after its control.

The same for resolve.py. There the damages made for the rule, and no others, have to lose their message.
"""
import re, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REL, PROGRAM, MAIN, ISA = "relocation.blood", "program.blood", "main.blood", "isa.blood"
R = "relocation refuses "
CONTROLS = [   # file, text of the check, what replaces it, the test that has to fail
    (REL, "r.kind != .Low32 && r.kind != .High32", "false", R + "another kind"),
    (REL, "r.symbol != array.name", "false", R + "an undefined symbol"),
    (REL, "r.addend < 0 || ", "", R + "an addend before the array"),
    (REL, " || r.addend >= (4 * array.words.len()).to_i64()", "", R + "an addend past the array"),
    (REL, "r.addend != 0", "false", R + "an addend inside the array"),
    (REL, "r.place % 8 != 0 || ", "", R + "a place between instructions"),
    (REL, "r.place % 64 == 0 || ", "", R + "a control word that reads as MOV32I"),
    (REL, " || r.place >= code.len()", "", R + "a place past the code"),
    (REL, "w & ~(MOV32I_REGISTER | MOV32I_IMMEDIATE) != MOV32I", "false", R + "other instructions"),
    (REL, "w & MOV32I_IMMEDIATE != 0", "false", R + "an occupied immediate"),
    (REL, "records[j].place == r.place", "false", R + "two records on one place"),
    (REL, "low != 1 || ", "", R + "a high half without its low half"),
    (REL, " || high != 1", "", R + "a low half without its high half"),
    (REL, "low != 1 || high != 1", "low == 0 || high == 0", R + "a third half"),
    (REL, ".Low32 => 0xd, .High32 => 0xe", ".Low32 => 0xe, .High32 => 0xd", "relocation records of the reference"),
    (PROGRAM, 'p.symbol == p.array', "false", "globals refuse one name for both symbols"),
    (PROGRAM, "!is_name(p.symbol) || ", "", "globals refuse other names"),
    (PROGRAM, "!is_name(p.array) || ", "", "globals refuse other names"),
    (PROGRAM, "s.len() == 0 || ", "", "globals refuse other names"),
    (PROGRAM, "s.len() > MAX_NAME || ", "", "globals refuse other names"),
    (PROGRAM, ' || s == "WARP_SZ"', "", "globals refuse other names"),
    (PROGRAM, "!(mark && s.len() > 1)", "!mark", "globals refuse other names"),
    (PROGRAM, "digit && i > 0", "digit", "globals refuse other names"),
    (PROGRAM, "n == 0 || ", "", "globals lengths"),
    (PROGRAM, "n > 256 || ", "", "globals lengths"),
    (PROGRAM, " || n & (n - 1) != 0", "", "globals lengths"),
    (MAIN, 'v > 0xffffffff || ', "", "globals command statuses"),
    (MAIN, ' || "$v" != args[i]', "", "globals command statuses"),
    (ISA, "v < 1 << width", "true", "globals refuse operands that do not fit"),
    (ISA, " if width == 32 => 0", " => 0", "globals refuse operands that do not fit"),
    (ISA, "n % 2 == 0 && ", "", "globals refuse operands that do not fit"),
]


def suite(where):
    """-> (names of failed tests, summary line)."""
    p = subprocess.run(["blood", "test", "--engine", "vm"], cwd=where, capture_output=True, text=True, timeout=300)
    text = p.stdout + p.stderr
    last = [s for s in text.splitlines() if "refused=" in s]
    # A control that no longer compiles proves nothing.
    assert last and last[-1].endswith("refused=0"), text
    return re.findall(r"^globals\.(.+?) \(depth .*\n  fail", text, re.M), last[-1]


where = Path(sys.argv[1])
failed, summary = suite(where)
assert not failed and "passed=0" not in summary, summary
for name, check, instead, test in CONTROLS:
    path = where / name
    good = path.read_text()
    assert good.count(check) == 1, f"{name}: {check!r} occurs {good.count(check)} times"
    path.write_text(good.replace(check, instead))
    try: failed, _ = suite(where)
    finally: path.write_text(good)
    assert test in failed, f"{name} without {check!r}: {test!r} still passes, failed: {failed}"
    print(f"red without {check.strip(' |')!r}: {test}")
print(f"{len(CONTROLS)} red controls, each caught by its own test")

here = Path(__file__).resolve().parent
source = (here / "resolve.py").read_text()
# Every rule is one call on one line and has its own name.
RULES = re.findall(r'^(.*)\bneed\((.*?), "([a-z0-9][^":]*)", f?"', source, re.M | re.I)
RULES = [(f'need({ok}, "{rule}"', rule) for _, ok, rule in RULES if not rule.startswith("emit ")]
assert len(RULES) == len({r for _, r in RULES}) == len(re.findall(r"(?<!def )\bneed\(", source)) - 3, "a rule without a name of its own"

# Parts of rules: text in resolve.py, what replaces it, a damage that is no longer refused with its message.
PARTS = [(f"{ok}{end}", f"{ok} or field == {field!r}{end}", damage) for ok, end, damages in (
    ("need(num(b, at, size) == must", ', "header"', {f: f for f in (
        "e_type", "e_machine", "e_version", "e_entry", "e_flags", "e_ehsize", "e_phentsize", "e_shentsize")}),
    ("need(is_ == must_be", ', "symbol"', {"name": "symbol 1, name", "binding": "array symbol weak", "other": "symbol 6, other", "section": "symbol 6, section",
                                          "value": "array one word later, section long enough", "size": "symbol 6, size"}),
    ("need(is_ == must_be", ', "section"', {f: f".text.global, {f}" for f in ("type", "flags", "link", "info", "alignment", "entry size", "address")}),
    ("need(is_ == must_be", ', "segment"', {f: f"program header 1, {f}" for f in (
        "type", "flags", "offset", "address", "physical address", "file size", "memory size", "alignment")}),
) for field, damage in damages.items()]
PARTS += [("need(has.get(tag) == values", f"need(has.get(tag) == values or tag == {tag:#x}", damage) for tag, damage in (
    (0x2F, "REGCOUNT (3, 6)"), (0x23, "MAX_STACK_SIZE (6, 8)"), (0x12, "MIN_STACK_SIZE (6, 8)"), (0x11, "FRAME_SIZE (6, 8)"),
    (0x37, "CUDA_API_VERSION (113,)"), (0x0A, "PARAM_CBANK (3, 524608)"), (0x19, "CBANK_PARAM_SIZE (4,)"),
    (0x17, "KPARAM_INFO (1, 0, 2224128)"), (0x1B, "MAXREG_COUNT (63,)"))]
PARTS += [
    ("at + 4 + size <= len(s.data) and ", "", "attribute past the end"),
    (" and size % 4 == 0", "", "attribute of three bytes"),
    ('strings[0] == b"" and ', "", "string table without its start"),
    (' and strings[-1] == b""', "", "string table without its end"),
    ("*range(1024), *(1 << k for k in range(10, 32))", "*range(1024)", "mask that lets bit 20 through"),
    ("for at in (HIGH, base):", "for at in (base,):", "halves swapped"),
    ('if v is not None and f["d"] != 255:', "if v is not None:", "value through R255"),
    ("wait == 4 or wait >> 5 == 1", "True", "waits of a control word zeroed"),
]


def blind(change):
    """What the damages say about a copy of resolve.py with one text replaced."""
    i, (old, new) = change
    assert source.count(old) == 1, f"resolve.py: {old!r} occurs {source.count(old)} times"
    path = where / f"resolve_{i}.py"
    path.write_text(source.replace(old, new))
    p = subprocess.run([sys.executable, "-IB", here / "damages.py", path, here / "fixtures"], capture_output=True, text=True, timeout=300)
    path.unlink()
    # The good files still pass and nothing ended by a Python error, so only the missed damages are left as the reason.
    assert p.returncode == 1 and re.fullmatch(r"[1-9]\d* damages missed, rules without a damage: .*\n", p.stderr), f"without {old!r}: {p.returncode}, {p.stderr}"
    return [line.split("\t")[1:] for line in p.stdout.splitlines() if line.startswith("missed\t")]


changes = [(call, call.replace("need(", "(lambda *_: None)(", 1)) for call, _ in RULES] + [(old, new) for old, new, _ in PARTS]
with ThreadPoolExecutor(4) as pool: results = list(pool.map(blind, enumerate(changes)))
accepted = 0
for (call, rule), missed in zip(RULES, results):
    own = [(name, got) for name, expected, got in missed if expected.split(":")[0] == rule]
    assert own and len(own) == len(missed), f"without {rule!r}: {missed}"
    passes = [name for name, got in own if got == "accepted"]
    accepted += bool(passes)
    print(f"red without {rule!r}: {len(own)} missed, " + (f"{passes[0]!r} is accepted" if passes else f"{own[0][0]!r} only gives {own[0][1]!r}"))
for (old, _, damage), missed in zip(PARTS, results[len(RULES):]):
    assert damage in [name for name, _, _ in missed], f"without {old!r}: {damage!r} is still refused, missed {missed}"
print(f"{len(RULES)} rules and {len(PARTS)} parts of rules of resolve.py, each missed by its own damage. Without {accepted} of the rules a damaged file is accepted")
