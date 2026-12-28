#!/usr/bin/env python3
"""Break one rule at a time. The test named for it has to fail by an assertion.

    python3 -IB changes.py                 inside the staged tree, with blood on the PATH. BOX="COMMAND..." goes before each blood
    python3 -IB changes.py control         only the control
    python3 -IB changes.py SHARD SHARDS    only every SHARDSth change, from number SHARD on

First the control: the package as it is passes every named test, and with a change that means nothing it still does.
Each run is a development build of one test. Three run at a time, in directories that are removed.
"""
import os, re, shlex, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ISA, PROVE, TERMS, TYPED, RUN, IMAGE, GRAPH, SEAL, FRONT = (f"{x}.blood" for x in ("isa", "prove", "terms", "typed", "run", "image", "graph", "seal", "front"))
BANK, OPERANDS, RULES = "a constant is only read from", "operands without an observed", "every rule gives"
ONE, GUARD, AROUND, PICKED = "one machine block with guards", "a guard that differs", "typed blocks of one machine", "what two ways hand over"
FORMS, MEET, LINKED = "each form with a table or data", "lanes that part at a branch", "an image gives its code"
# A number is that of the wrong program in review_tests.blood.
SAYS, NAMED, WAITS, WRITES, FIFTEEN = "a program may not store where", "a proof names what", "waits hold with and without", "a run stops if somebody writes", "the sections that count"
FALSE, KEPT, AWAY = "a load under a predicate that is always false", "a load kept from before a loop", "a barrier for a number that depends"
# These are in attack_tests.blood and origin_tests.blood.
HALVES, WHOLE, RACE, FALSE_4 = "v3 attack N1a", "v3 attack N1b", "v3 attack N2", "v3 attack T1-T2"
LOOSE, STORE, HALF, SUM = "a load that nobody writes to on one way", "a store that has its own address on one way", "half a pointer is no number", "the sum of two addresses"
BY_HAND, AROUND_PART, BACK, NO_LANE = "a typed program that was changed by hand", "code around a part that stores", "code behind a part that comes back", "no lane ever does this load, and the code in front"
ONLY_COMPARED = "no lane ever does this load, and only the comparison"
NEVER_HOLDS, NAMES_PART = "what can never hold is false", "a proof of a part names"
# These are in round4_tests.blood.
PART_READS, PART_JOINS = "M1 a part that reads halves", "M1b also when it puts all 64 bits"
# The fused product, loads that stay, and what the reviews of both kernels and long runs with random programs found.
DOES, VALUES, STEADY, WORDS = "the added instructions are proven", "a signed byte, a half and a fused product", "a proof names the loads that nobody changes", "known instructions have known words"
FOR_EVER, PASSES, ADDRESS, LOOKUP, SAME, SUCH = "a barrier waits for no warp", "a load of two bytes passes", "a value that only some lanes loaded", "a lookup for some lanes", "a pick with the same value", "a program with such a pick"
MADE_UP = "a made-up float operation"
LITTLE = "a run in which one rule gives little"
CHANGES = [
    (ISA, "else if bank == 2 { image? } else { return .None }", "else { image ?? seen }", BANK),
    (ISA, "if offset | bits == bits { .Some(((offset", "if offset % 4 == 0 { .Some(((offset", BANK),
    (ISA, "(i.args[next] is .Half { .. } && i.op != .MovImm)", "false", OPERANDS),
    (PROVE, "if out.block != around.block { fail refused }", "", AROUND),
    (PROVE, "let when = if through { on } else { not(mut p, on) }", "let when = on", ONE),
    (PROVE, "if when != always && (s.act is", "if false && (s.act is", AROUND),
    (PROVE, "args.push(pick(mut p, when, out.args[n], around.args[n]))", "args.push(pick(mut p, when, around.args[n], out.args[n]))", PICKED),
    (PROVE, "args.push(pick(mut p, when, out.args[n], around.args[n]))", "args.push(out.args[n])", PICKED),
    (PROVE, "t.types[t.regions[b].params[n]] == .Long { fail refused }", "t.types[t.regions[b].params[n]] == .Flag { fail refused }", PICKED),
    (PROVE, "{ begins[b] ?? { fail Refused { why: .OtherShape(b) } } }", "{ begins[b] ?? 0 }", AROUND),
    (PROVE, "for b in g.slice(1, g.len()) { if !places[b].homes.is_empty() { return false } }", "", AROUND),
    (PROVE, "effects.push(Effect { kind: kind(i.op), at, values, when: l.on })", "effects.push(Effect { kind: kind(i.op), at, values, when: truth(mut p, true) })", ONE),
    (PROVE, "|| wanted.effects[k] != did.effects[k]", "|| wanted.effects[k].at != did.effects[k].at || wanted.effects[k].values != did.effects[k].values || wanted.effects[k].kind != did.effects[k].kind", GUARD),
    (PROVE, "load_words(mut p, mut e, true, there, words, here)", "load_words(mut p, mut e, true, there, words, truth(mut p, true))", GUARD),
    (PROVE, "if k >= m.data.len() || m.data[k] != t.data[k] {", "if k >= m.data.len() {", FORMS),
    (PROVE, "if number_of == IMAGE_BANK &&", "if", FORMS),
    (PROVE, "32 - n, n)", "31 - n, n)", FORMS),
    (PROVE, "if k < 2 || k & (k - 1) != 0 { return [lost] }", "if k < 2 { return [lost] }", FORMS),
    (PROVE, ".ShiftLeftHigh => if i.args[1] == .Reg(ZERO_REG) &&", ".ShiftLeftHigh => if", FORMS),
    (PROVE, ".LessMask => {\n            let on = compare(mut p, .Lt, false, x[1], x[2])", ".LessMask => {\n            let on = compare(mut p, .Le, false, x[1], x[2])", FORMS),
    (PROVE, "bytes_of(mut p, x[1], x[3], which)", "bytes_of(mut p, x[3], x[1], which)", FORMS),
    (PROVE, "if high { high_half(mut p, long) }", "if !high { high_half(mut p, long) }", FORMS),
    (PROVE, "one_byte(mut p, mut e, at, l.on)", "load_words(mut p, mut e, false, at, 1, l.on)", FORMS),
    (TERMS, " && digits[k + n] != 4 {", " {", RULES),
    (TERMS, "if which & 0x8888 != 0 || which >> 16 != 0", "if which >> 16 != 0", RULES),
    (TERMS, "(x >> at) & ((1 << size) - 1) == 0 {", "x >> 32 == 0 {", RULES),
    (TERMS, "(n == 0 || n == LOW)", "(n == 0 || n > 15)", RULES),
    (TERMS, "if v == 0 { n[2] } else { x }", "x", RULES),
    (TYPED, "if nearest { found = .Some(d) }", "found = .Some(d)", MEET),
    (RUN, "until = .Some(at)\n", "\n", MEET),
    (IMAGE, "high: how == 14", "high: how == 13", LINKED),
    (IMAGE, "(how != 13 && how != 14) ||", "", LINKED),
    (IMAGE, '|| all[home].name != ".nv.global.init"', "", LINKED),
    (IMAGE, "|| out.program.blocks[b].insts[k].args[1] != .Imm(0)", "|| false", LINKED),
    (IMAGE, "if !found { fail Refused { why: .Image(l.at) } }", "", LINKED),
    # F1. The same for a warp, and the same for the block.
    (GRAPH, "if k == .Barrier && (on != .Block || out.block_apart[b])", "if k == .Barrier && out.block_apart[b]", "A22a"),
    (GRAPH, "if k == .Barrier && (on != .Block || out.block_apart[b])", "if k == .Barrier && on != .Block", "A22b"),
    (GRAPH, "(k == .Barrier || k == .Cross) && (picks || out.apart[b])", "k == .Barrier && (picks || out.apart[b])", "A20 A21 A23"),
    (GRAPH, "if is_warp_number(i, state) => .Warp", "if is_warp_number(i, state) => .Block", "A22a"),
    (GRAPH, "if out.block_apart[b] && s == .Block { s = .Warp }", "", AWAY),
    (GRAPH, "return if stays { all } else { .Differs }", "return all", "a barrier for a number that somebody can write"),
    (GRAPH, "if last.op == .Exit && last.when != NEVER { out.push(n) }", "", "a barrier after one warp has ended"),
    (GRAPH, "if part[x] && behind(", "if false && behind(", "a barrier that one warp never gets to"),
    (GRAPH, "if part[x] && behind(", "if false && behind(", FOR_EVER),
    # F2. Only what the checks have seen is proven.
    (PROVE, "if !on_a_way[at] { fail Refused { why: .Unreached(at) } }", "", "A27a"),
    (PROVE, "if !on_a_way[at] { fail Refused { why: .Unreached(at) } }", "", "a part behind a jump"),
    # F4. What counts as a load for a wait.
    (GRAPH, "if kind(i.op) == .TexLoad && i.when != NEVER {", "if kind(i.op) == .TexLoad {", "A28"),
    (GRAPH, "kind(i.op) == .TexLoad && i.when != NEVER && (guarded_count", "kind(i.op) == .TexLoad && (guarded_count", "A34"),
    (GRAPH, "if guarded_count || i.when == ALWAYS { for r", "if true { for r", WAITS),
    (GRAPH, "std.num.min(old.after[r], q.after[r])", "std.num.max(old.after[r], q.after[r])", WAITS),
    (PROVE, "if i.texture && i.when != NEVER && as_truth(p, l.when) == .Some(false)", "if false && as_truth(p, l.when) == .Some(false)", ONLY_COMPARED),
    (TERMS, "if a == b { return truth(mut p, holds(rel, signed, 0, 0)) }", "", FALSE),
    (PROVE, "if !wanted.loads.contains(l) {", "if wanted.loads.find_index({ w => w.shared == l.shared && w.at == l.at && w.bytes == l.bytes && w.after == l.after }).is_none() {", "a load under a predicate that the typed"),
    # F5 and F6. Where a load stands between stores and barriers.
    (PROVE, "stays: !shared && e.quiet.contains(at)", "stays: !shared", "A11"),
    (PROVE, "stays: !shared && e.quiet.contains(at)", "stays: !shared", "A13"),
    (PROVE, "for x in e.effects { if x.kind != unseen { s.after += 1 } }", "", "A11"),
    (PROVE, "if x.kind != unseen { s.after += 1 }", "if x.kind != unseen && x.kind != .Barrier { s.after += 1 }", "A13"),
    (PROVE, "&& x.after == s.after { s.turn += 1 } }", "&& x.after == s.after { s.turn += 0 } }", "A16"),
    (PROVE, "if i.texture && !l.stays && wanted.loads", "if false && wanted.loads", "A32"),
    (PROVE, "u64 { seen(mut p, block, [", "u64 { seen(mut p, 0, [", KEPT),
    (PROVE, "for a in leaned { out.assumes.push(.NeverWritten(a)) }", "", NAMED),
    (PROVE, "{ out.assumes.push(.GuardedLoadsCount) }", "{}", NAMED),
    (PROVE, "{ out.assumes.push(.WarpNumber) }", "{}", NAMED),
    (TYPED, "|| t.unwritten.contains(a) { fail", "|| false { fail", SAYS),
    (TYPED, "if a is .Unclear | .Data(_) ||", "if a is .Data(_) ||", SAYS),
    (TYPED, "if from[to].is_empty() { fail Refused { why: .Typed(at) } }", "", SAYS),
    (RUN, "return if still { fail .Written(at) } else { x }", "return x", WRITES),
    (RUN, "if w.kept.contains(at + 4 * k) { fail .Written(at + 4 * k) }", "", WRITES),
    # F7 and F9. Programs that mean nothing, and the list of sections.
    (PROVE, "let _ = place(m)?", "", "A29"),
    (TYPED, "check_guarded(t)?", "", "A30"),
    (TYPED, "for f in only[a] { if f != on { found.push(f) } }", "", "A30"),
    (TYPED, "if !on_a_way[b] { fail Refused { why: .Typed(at) } }", "", "A31"),
    # R1. An address made of the halves of others, one that is a number on some ways, and code around a part.
    (TYPED, "    check_pointers(t)?", "", HALVES),
    (TYPED, "    check_pointers(t)?", "", WHOLE),
    (TYPED, "    check_pointers(t)?", "", RACE),
    (TYPED, "whole.contains(x - x % 8)", "whole.contains(x)", HALF),
    (TYPED, "for a in t.unwritten { if a is .Setting(x) { whole.push(x) } }", "", HALF),
    (TYPED, "if s.act is .LongSetting(x) { whole.push(x) }", "", HALF),
    (TYPED, "if o.loose && !from.is_empty() && !from.contains(.Unclear) { from.push(.Unclear) }", "", LOOSE),
    (TYPED, "if o.loose && !from.is_empty() && !from.contains(.Unclear) { from.push(.Unclear) }", "", STORE),
    (TYPED, "if out[p].take(x.from, x.loose) { again = true }", "if out[p].take(x.from, false) { again = true }", LOOSE),
    (TYPED, "(!x.from.is_empty() || (x.loose && factor != 1))", "!x.from.is_empty()", SUM),
    (TYPED, "(!x.from.is_empty() || (x.loose && factor != 1))", "(x.loose && factor != 1)", SUM),
    (TYPED, "    check_values(t)?", "", BY_HAND),
    (TYPED, "|| t.types[v] != gives[k]", "", BY_HAND),
    (TYPED, "if given[v] || t.home[v] != b || t.types", "if t.home[v] != b || t.types", BY_HAND),
    (TYPED, "if given.contains(false) { fail Refused { why: .Typed(0) } }", "", BY_HAND),
    (PROVE, "check_around(mut whole_code, t, places, used, leaned, to)?", "", AROUND_PART),
    (FRONT, "for x in w.puts { if !used[x.block]", "for x in w.puts { if false && !used[x.block]", AROUND_PART),
    (FRONT, ".Some(.Reg(r)) => suspects.push(s[r]),", ".Some(.Reg(_)) => {}", AROUND_PART),
    (FRONT, "else { return [x for x in [low, high] if as_number(p, x).is_none()] }", "else { return [] }", AROUND_PART),
    (FRONT, "for r in t.regions { for step in r.steps { if step.act is .Setting(x) { suspects.push(bank(mut w.pool, 0, x)) } } }", "", PART_READS),
    (FRONT, "for r in t.regions { for step in r.steps { if step.act is .Setting(x) { suspects.push(bank(mut w.pool, 0, x)) } } }", "", PART_JOINS),
    (PROVE, "|| (places[0].at.is_some() && !on_a_way[from])", "|| places[0].at.is_some()", BACK),
    # R3. Loads that no lane ever does.
    (PROVE, "check_never(whole_code)?", "", FALSE_4),
    (PROVE, "check_never(whole_code)?", "", NO_LANE),
    (GRAPH, "check_never(walk(p))?", "", NO_LANE),
    (FRONT, "learn(mut w.pool, on, target(end) == .Some(to), mut there)", "{}", NO_LANE),
    (FRONT, "target(end) == .Some(to), mut there", "target(end) != .Some(to), mut there", NO_LANE),
    (FRONT, "if old[n] != there[n] && old[n] != none {", "if false {", NO_LANE),
    (TERMS, "|| as_number(p, b) == .Some(if signed { 0x80000000 } else { 0 })", "", FALSE_4),
    (TERMS, "if denied.all({ y => parts.contains(y) }) { return truth(mut p, false) }", "", FALSE_4),
    (TERMS, "if denied.all({ y", "if denied.any({ y", NEVER_HOLDS),
    (TERMS, "if denied.all({ y", "if denied.any({ y", RULES),
    (TERMS, "== .Some(if signed { 0x7fffffff } else { LOW }) ||", "== .Some(LOW) ||", NEVER_HOLDS),
    (TERMS, "{ 0x80000000 } else { 0 })", "{ 0x80000000 } else { 1 })", RULES),
    # The result names what it rests on.
    (PROVE, "if !leaned.is_empty() { for a in to { out.assumes.push(.StoresStayOut(a)) } }", "", NAMED),
    (PROVE, "if shuffles { out.assumes.push(.FullWarps) }", "", NAMED),
    (PROVE, "{ out.assumes.push(.CodeBefore(w.first[at])) }", "{}", NAMES_PART),
    (PROVE, "{ out.assumes.push(.CodeBehind(w.first[at])) }", "{}", NAMES_PART),
    (SEAL, "31014f2c09942693c8f6b9b88a2fc71c9a5462981e4d23be822e0688dd650a23", "f2e5e700e88559036275672244377ed6440a6fd5b3902ac18805eaf244b532e6", FIFTEEN),
    # What came with the fused product and with loads that stay.
    (PROVE, "[pick(mut p, on, x[1], x[2])]", "[pick(mut p, on, x[2], x[1])]", DOES),
    (PROVE, ".MinImm => {\n            let on = compare(mut p, .Lt, false, x[1], x[2])", ".MinImm => {\n            let on = compare(mut p, .Lt, true, x[1], x[2])", DOES),
    (PROVE, ".FFma => [float(mut p, .Fma,", ".FFma => [float(mut p, .FmaFlush,", DOES),
    (RUN, "if x[0] >> 7 & 1 == 1 { x[0] & 0xff | 0xffffff00 } else", "if false { 0 } else", VALUES),
    (PROVE, "    out.steady = unwritten.clone()\n", "    out.steady = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9]\n", STEADY),
    (ISA, 'row("LD.E", 0xc4800000001c0000, [.Write(1), .Wide(0x7c)])', 'row("LD.E", 0xc4800000001c0000, [.Write(1), .Wide(0x3c)])', WORDS),
    # What the reviews of the two kernels planted and no test noticed.
    (TYPED, "| .LoadByte { .. } | .LoadHalf { .. } | .Store", "| .LoadByte { .. } | .Store", ADDRESS),
    (PROVE, ".LoadByte { at } | .LoadHalf { at } => .Some(at)", ".LoadByte { at } => .Some(at)", PASSES),
    (PROVE, "(s.act is .Barrier { .. } | .Lookup { .. } | .Above { .. })", "(s.act is .Barrier { .. } | .Above { .. })", LOOKUP),
    # What long runs with random programs found.
    (TERMS, "if yes == no { return yes }", "", SAME),
    (TERMS, "if yes == no { return yes }", "", SUCH),
    ("terms_tests.blood", "if x.len() > 2 { x[2] } else { 0 }", "x[x.len() - 1]", MADE_UP),
    ("terms_tests.blood", "const OFTEN: u64 = 10", "const OFTEN: u64 = 20", LITTLE),
]
CONTROL = [(None, "", "", test) for test in dict.fromkeys(c[3] for c in CHANGES)] + [(PROVE, "// Whether machine code", "// If machine code", ONE)]


def run(change):
    name, old, new, test = change
    work = Path(tempfile.mkdtemp(prefix="flow-change.", dir=os.environ.get("TMPDIR", HERE)))
    try:
        for f in (HERE / "controlflow").glob("[!.]*.blood"):
            shutil.copy(f, work)
        if name:
            text = (work / name).read_text()
            if text.count(old) != 1:
                return f"stale, {text.count(old)} places"
            (work / name).write_text(text.replace(old, new))
        box = [a.replace("WORK", str(work)) for a in shlex.split(os.environ.get("BOX", ""))]
        r = subprocess.run([*box, "blood", "test", "--dev", "--engine", "native", "--timeout", "120", "-k", test], cwd=work, capture_output=True, text=True)
        out = r.stdout + r.stderr
        one = re.search(r"picked=1 executed=1 passed=(\d) failed=(\d) skipped=0 refused=0", out)
        if one and one[1] == "1":
            return "passes"
        # An assertion in a function that the test calls is told as a trap.
        if one and (at := re.search(r"(?:assert failed in .*\(|blood trap: assertion_failed in .* at )(\w+_tests\.blood:\d+)\b", out)):
            return "caught at " + at[1]
        return "no verdict: " + " ".join(out.split())[-300:]
    finally:
        shutil.rmtree(work)


def table(title, rows, wanted):
    good = 0
    with ThreadPoolExecutor(3) as pool:
        for (i, row), verdict in zip(rows, pool.map(run, [row for _, row in rows]), strict=True):
            good += verdict.startswith(wanted)
            cut = [" ".join(s.split())[:80] or "(removed)" for s in row[1:3]] if row[0] else ["as it is"]
            print(title, i, row[0] or "-", " -> ".join(cut), row[3], verdict, sep="\t", flush=True)
    print(f"{good}/{len(rows)} {title} as expected", flush=True)
    return good == len(rows)


what, control, changes = sys.argv[1:], list(enumerate(CONTROL)), list(enumerate(CHANGES))
if what == ["control"]: changes = []
elif len(what) == 2 and all(w.isdigit() for w in what): control, changes = [], changes[int(what[0])::int(what[1])]
elif what: sys.exit(__doc__)
ok = not control or table("control", control, "passes")
ok = (not changes or table("change", changes, "caught")) and ok
print("PASS changes" if ok else "FAIL changes")
sys.exit(not ok)
