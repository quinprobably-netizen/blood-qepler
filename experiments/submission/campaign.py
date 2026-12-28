#!/usr/bin/env python3
"""Break one guard at a time and see whether the test that is there for it says so.

  campaign.py control          the unchanged sources: every named test alone, then all 63. Then five cases that this
                               script itself has to refuse, among them an endless test and a build that fails
  campaign.py explorations     ten broken hosts, all 63 tests. Five of them have to fail at the one rule that names their fault
  campaign.py program          release.sh, unoptimized: once as it is, then with four programs that say too little or too much
  campaign.py SHARD OF         the variants whose number is SHARD modulo OF, without the two large explorations: 61 tests
  campaign.py named [NAME...]  only the named test of these variants, for a quick look

For a sandbox that is already in place, in a folder with this file and `inputs`, which `collect.sh inputs` writes. It needs Blood, Clang and Python, and writes only below TMPDIR. `inputs` stays as
it is. One CASE line for each variant: the named test, its reason in Blood's words, the text of the line it stopped at,
and which other tests failed. A variant counts only if every test ran to its end, and the named one failed for the kind of
reason given here. An endless test, a build that fails or a trap elsewhere does not count. Exits 0 only if all of them do.
"""
import concurrent.futures, hashlib, json, os, re, shutil, signal, subprocess, sys, tempfile, threading, time
from pathlib import Path

INPUTS = Path(__file__).resolve().parent / "inputs"
# Blood's words for a failed assertion, and for a test that ends because the host refused something it should not.
ASSERTED, REFUSED = "blood failure: assert failed in ", " returned error "

P, H, M, C, R, A = "plan.blood", "host.blood", "methods.blood", "card.blood", "rehearsal.blood", "main.blood"
RELEASE = "phase is .Filling | .Armed | .Published)"
ABANDON = "    if at_card(h.jobs[i].phase) { h.jobs[i].phase = .Quarantined(.Abandoned) }\n"
AT_CARD = "{ p is .Ringing | .InFlight | .Complete }"
POLL = "if s.source != h.jobs[i].plan.blocks.fence.source(t.owner) { fail .WrongSource }"
READ = "    if r.source != p.blocks.out.source(t.owner) { fail .WrongSource }\n"
SHORT = "    if r.bytes.len() != 4 * p.lanes { fail .ShortRead }\n"
FAULT = "    if r.source.owner == t.owner && r.health is .Faulted {\n        h.jobs[i].phase = .Quarantined(.Faulted)\n        fail .Faulted\n    }\n"
BUSY = "    for j in h.jobs { if j.plan.owner == owner && !(j.phase is .Released | .Published) { fail .Busy } }\n"
HOLD = '    for j in h.jobs {\n        if j.phase is .Released { continue }\n        for (role, wanted) in made.blocks.all() {\n            for (_, held) in j.plan.blocks.all() {\n                // Addresses mean something only within one context, allocations everywhere.\n                if wanted.backing == held.backing || (j.plan.owner == owner && share_page(wanted, held)) { fail .Held(role) }\n            }\n        }\n    }\n'
HELD = "wanted.backing == held.backing || (j.plan.owner == owner && share_page(wanted, held))"
SHARED = "block.backing == earlier.backing || share_page(block, earlier)"
FAULTED = "if r.source.owner == t.owner && r.health"
PUBLISHED = "    Output { ticket: t, bytes: r.bytes.clone() }\n"
RING = "bell.owner != e.owner || !(e.front is .Idle) || bell.at >= TOP || bell.words > (TOP - bell.at) / 4"
WINDOW = "w.owner == owner && at >= b.at && bytes <= b.bytes && at - b.at <= b.bytes - bytes && (w.writable || !write)"
MUTANTS = {
    # Findings 1 and 2 of the review, and the two that belong to them.
    "lost-goes-on": ("lost before the doorbell", H, "    if !h.attached.contains(t.owner) { fail .Detached }\n    i\n", "    i\n"),
    "detach-forgets": ("contexts side by side", H, "    for j in mut h.jobs { if j.plan.owner == owner && at_card(j.phase) { j.phase = .Quarantined(.Detached) } }\n", ""),
    "detach-stays": ("contexts and numbers", H, "    h.attached.retain { o => o != owner }\n", ""),
    "detach-all": ("contexts side by side", H, "if j.plan.owner == owner && at_card(j.phase) {", "if at_card(j.phase) {"),
    "fault-after-length": ("fault behind a bad reading", H, FAULT + READ + SHORT, READ + SHORT + FAULT),
    "fault-after-source": ("fault behind a bad reading", H, FAULT + READ, READ + FAULT),
    "fault-of-others": ("wrong tickets and sources", H, "if r.source.owner == t.owner && r.health", "if r.health"),
    "fault-stays": ("fault behind a bad reading", H, "        h.jobs[i].phase = .Quarantined(.Faulted)\n", ""),
    "publish-unasked": ("wrong tickets and sources", H, "    if !(r.health is .Clean) { fail .HealthUnknown }\n", ""),
    "publish-short": ("wrong tickets and sources", H, SHORT, "    if r.bytes.len() > 4 * p.lanes { fail .ShortRead }\n"),
    "publish-long": ("wrong tickets and sources", H, SHORT, "    if r.bytes.len() < 4 * p.lanes { fail .ShortRead }\n"),
    "publish-owner": ("wrong tickets and sources", H, READ, "    if r.source.at != p.blocks.out.at || r.source.backing != p.blocks.out.backing { fail .WrongSource }\n"),
    "publish-address": ("wrong tickets and sources", H, READ, "    if r.source.owner != t.owner || r.source.backing != p.blocks.out.backing { fail .WrongSource }\n"),
    "publish-allocation": ("wrong tickets and sources", H, READ, "    if r.source.owner != t.owner || r.source.at != p.blocks.out.at { fail .WrongSource }\n"),
    "publish-twice": ("wrong tickets and sources", H, "    h.jobs[i].phase = .Published\n", ""),
    "poll-owner": ("wrong tickets and sources", H, POLL, "if s.source.at != h.jobs[i].plan.blocks.fence.at || s.source.backing != h.jobs[i].plan.blocks.fence.backing { fail .WrongSource }"),
    "poll-address": ("wrong tickets and sources", H, POLL, "if s.source.owner != t.owner || s.source.backing != h.jobs[i].plan.blocks.fence.backing { fail .WrongSource }"),
    "poll-allocation": ("wrong tickets and sources", H, POLL, "if s.source.owner != t.owner || s.source.at != h.jobs[i].plan.blocks.fence.at { fail .WrongSource }"),
    "poll-at-least": ("foreign number in the fence", H, "if s.word != t.submission {", "if s.word < t.submission {"),
    "poll-foreign-stays": ("foreign number in the fence", H, "        h.jobs[i].phase = .Quarantined(.ForeignFence(s.word))\n", ""),
    "arm-unread": ("partial fill", H, "        if back.bytes != w.bytes { fail .NotWritten(w.role) }\n", ""),
    "arm-source": ("read back from elsewhere", H, "        if back.source != b.source(t.owner) { fail .WrongSource }\n", ""),
    "release-complete": ("wrong tickets and sources", H, RELEASE, RELEASE[:-1] + " | .Complete)"),
    "release-in-flight": ("idle engine is no completion", H, RELEASE, RELEASE[:-1] + " | .InFlight)"),
    "release-ringing": ("doorbell replies", H, RELEASE, RELEASE[:-1] + " | .Ringing)"),
    "release-quarantined": ("giving up", H, RELEASE, RELEASE[:-1] + " | .Quarantined(_))"),
    "release-not-lost": ("giving up", H, "    let i = h.find(t)?\n    let phase = h.jobs[i].phase\n", "    let i = h.find(t)?\n    if !h.attached.contains(t.owner) { fail .Detached }\n    let phase = h.jobs[i].phase\n"),
    "release-keeps-copies": ("contexts and numbers", H, "    h.jobs[i].plan.writes.clear()\n", ""),
    "abandon-ringing": ("giving up", H, AT_CARD, "{ p is .InFlight | .Complete }"),
    "abandon-complete": ("giving up", H, AT_CARD, "{ p is .Ringing | .InFlight }"),
    "rang-unknown-runs": ("doorbell replies", H, ".Unknown => .Quarantined(.DoorbellUnknown),", ".Unknown => .InFlight,"),
    "rang-unknown-armed": ("doorbell replies", H, ".Unknown => .Quarantined(.DoorbellUnknown),", ".Unknown => .Armed,"),
    "launch-unrecorded": ("doorbell replies", H, "    h.jobs[i].phase = .Ringing\n", ""),
    "admit-other-die": ("memory of others", H, HELD, "j.plan.owner == owner && (wanted.backing == held.backing || share_page(wanted, held))"),
    "admit-addresses": ("memory of others", H, HELD, "wanted.backing == held.backing"),
    "admit-busy": ("published and not released", H, BUSY, ""),
    "admit-held-first": ("published and not released", H, BUSY + HOLD, HOLD + BUSY),
    "admit-beside-published": ("memory of others", H, BUSY, BUSY.replace(".Released | .Published", ".Released")),
    "admit-published": ("memory of others", H, "        if j.phase is .Released { continue }\n", "        if j.phase is .Released | .Published { continue }\n"),
    "admit-quarantined": ("late fence", H, "        if j.phase is .Released { continue }\n", "        if j.phase is .Released | .Quarantined(_) { continue }\n"),
    "numbers-repeat": ("contexts and numbers", H, "    h.submission += 1\n", "    if h.submission == 0 { h.submission += 1 }\n"),
    "numbers-start-over": ("contexts and numbers", H, "    if h.submission == std.u32.MAX { fail .Exhausted }\n", "    if h.submission == std.u32.MAX { h.submission = 0 }\n"),
    "generation-repeats": ("contexts and numbers", H, "    h.generation += 1\n", "    h.generation = 1\n"),
    "attach-twice": ("contexts and numbers", H, "    for o in h.attached { if o.die == die && o.context == context { fail .Attached } }\n", ""),
    "attach-once-per-die": ("contexts side by side", H, "if o.die == die && o.context == context {", "if o.die == die {"),
    "admit-lost": ("contexts and numbers", H, "pub fn Host.admit(mut h: Host, owner: Owner, r: Request) -> Ticket fails { Denied } {\n    if !h.attached.contains(owner) { fail .Detached }\n", "pub fn Host.admit(mut h: Host, owner: Owner, r: Request) -> Ticket fails { Denied } {\n"),
    "abandon-anything": ("giving up", H, "    if at_card(h.jobs[i].phase) { h.jobs[i].phase = .Quarantined(.Abandoned) }\n", "    h.jobs[i].phase = .Quarantined(.Abandoned)\n"),
    "rang-not-called-runs": ("doorbell replies", H, ".NotCalled => .Armed,", ".NotCalled => .InFlight,"),
    "poll-zero": ("idle engine is no completion", H, "    if s.word == 0 { return false }\n", ""),
    "plan-pages": ("plan ranges", P, SHARED, "block.backing == earlier.backing"),
    "plan-backing": ("plan memory", P, SHARED, "share_page(block, earlier)"),
    "plan-place": ("plan memory", P, "        if block.place != (if role is .Stack { Place.Video } else { .System }) { fail .WrongPlace(role) }\n", ""),
    "plan-one-unit": ("plan refusals", P, "stack_total(r.units, each), STACK_STEP)", "stack_total(1, each), STACK_STEP)"),
    "plan-short-fence": ("plan ranges", P, "(.Fence, 16, 16)", "(.Fence, 4, 16)"),
    "plan-zero": ("plan refusals", P, "    if submission == 0 { fail .Zero }\n", ""),
    "plan-floor": ("plan ranges", P, "block.at < FLOOR || ", ""),
    "plan-more-units": ("plan refusals", P, "const MOST_UNITS: u64 = 16", "const MOST_UNITS: u64 = 17"),
    "plan-fewer-units": ("plan refusals", P, "const MOST_UNITS: u64 = 16", "const MOST_UNITS: u64 = 15"),
    "stack-half": ("stack sizes", P, "64 * (32 *", "32 * (32 *"),
    "stack-no-low": ("stack sizes", P, "32 * (low + high)", "32 * high"),
    "stack-no-high": ("stack sizes", P, "32 * (low + high)", "32 * low"),
    "stack-no-local": ("stack sizes", P, "32 * (low + high) + ", ""),
    "stack-no-calls": ("stack sizes", P, " + field(descriptor, 47)", ""),
    "stack-whole-word": ("stack sizes", P, " & 0xffffff).to_u64()", ").to_u64()"),
    "stack-no-step": ("stack sizes", P, "(units * each + STACK_STEP - 1) / STACK_STEP * STACK_STEP", "units * each"),
    "flush-code": ("commands by hand", M, "[FLUSH_CODE | FLUSH_CB]", "[FLUSH_CB]"),
    "flush-constants": ("commands by hand", M, "[FLUSH_CODE | FLUSH_CB]", "[FLUSH_CODE]"),
    "mask-first": ("commands by hand", M, "STACK_SIZE_0, [high(stack_each), low(stack_each), 0xff]", "STACK_SIZE_0, [high(stack_each), low(stack_each), 0]"),
    "mask-second": ("commands by hand", M, "STACK_SIZE_1, [high(stack_each), low(stack_each), 0xff]", "STACK_SIZE_1, [high(stack_each), low(stack_each), 0]"),
    # Numbers that plan and card share. Only "commands by hand" can tell.
    "shared-class": ("commands by hand", M, "COMPUTE_CLASS: u32 = 0xa1c0", "COMPUTE_CLASS: u32 = 0xa0c0"),
    # The fence, field by field.
    "shared-semaphore": ("commands by hand", M, "SEMAPHORE_ADDRESS_HIGH: u64 = 0x10", "SEMAPHORE_ADDRESS_HIGH: u64 = 0x14"),
    "shared-release": ("commands by hand", M, "RELEASE: u32 = 0x2", "RELEASE: u32 = 0x1"),
    "fence-subchannel": ("commands by hand", M, "{ 0 } else { 1 } }", "{ 1 } else { 1 } }"),
    "fence-hasty": ("commands by hand", P, "submission, RELEASE, 0]", "submission, RELEASE | RELEASE_WFI_DIS, 0]"),
    "fence-short": ("commands by hand", P, "submission, RELEASE, 0]", "submission, RELEASE | RELEASE_4BYTE, 0]"),
    "fence-no-interrupt": ("commands by hand", P, "submission, RELEASE, 0]", "submission, RELEASE]"),
    "fence-halves": ("commands by hand", P, "[high(b.fence.at), low(b.fence.at), submission", "[low(b.fence.at), high(b.fence.at), submission"),
    "card-fence-hasty": ("wait and fence need each other", C, "    if form == CONSECUTIVE && method <= SEMAPHORE_ACT && ", "    if false && method <= SEMAPHORE_ACT && "),
    "card-fence-packed": ("wait and fence need each other", C, "        if e.waits(method, count.to_u32()) { return false }\n", ""),
    "card-fence-always-waits": ("wait and fence need each other", C, "value & RELEASE_WFI_DIS == 0 && e.work", "e.work"),
    "card-fence-long": ("bytes of the fence", C, "if value & RELEASE_4BYTE == 0 { for", "if true { for"),
    "card-fence-any": ("every wrong bit", C, "            if value & ~(RELEASE_WFI_DIS | RELEASE_4BYTE) != RELEASE { fail .Command(method) }\n", ""),
    "card-interrupt": ("every wrong bit", C, "INTERRUPT => if value != 0 { fail .Command(method) },", "INTERRUPT => {}"),
    "card-subchannel": ("subchannels", C, "    if (header >> 13 & 7).to_u64() != subchannel(method) { fail .Command(method) }\n", ""),
    "shared-flush": ("commands by hand", M, "FLUSH_CB: u32 = 0x1000", "FLUSH_CB: u32 = 0x100"),
    "card-ring-owner": ("doorbell in the wrong place", C, RING, RING.replace("bell.owner != e.owner || ", "")),
    "card-ring-busy": ("doorbell in the wrong place", C, RING, RING.replace("!(e.front is .Idle) || ", "")),
    "card-ring-drops": ("doorbell in the wrong place", C, "    if e.front is .Hung(_) { return }\n", "    if !(e.front is .Idle) { return }\n"),
    "card-ring-revives": ("doorbell in the wrong place", C, "    if e.front is .Hung(_) { return }\n", "    if e.front is .Hung(_) { e.front = .Idle }\n"),
    "card-ring-far": ("doorbell in the wrong place", C, RING, RING.replace("bell.at >= TOP || ", "")),
    "card-header-bound": ("doorbell length", C, "    if e.end - e.at < 4 { fail .Truncated }\n", ""),
    "card-data-bound": ("doorbell length", C, "    if 4 * count > e.end - e.at - 4 { fail .Truncated }\n", ""),
    "card-no-wait": ("wait and fence need each other", C, "    if method == SERIALIZE && e.work.is_some() { return false }\n", ""),
    "card-launch-twice": ("second launch without a wait", C, "    if e.work.is_some() { fail .Command(LAUNCH) }\n", ""),
    "card-flush-any": ("every wrong bit", C, "            if value & ~(FLUSH_CODE | FLUSH_CB | FLUSH_GLOBAL) != 0 { fail .Command(method) }\n", ""),
    "card-flush-no-data": ("flush without the descriptor", C, "            if value & FLUSH_GLOBAL != 0 { drop_lines(mut e, .Data) }\n", ""),
    "card-mask": ("every wrong bit", C, "        e.must(size + 8, 0xff)?\n", ""),
    "card-share": ("every wrong bit", C, "reachable(share)? * card.units", "each * card.units"),
    "card-tail": ("bytes behind the code", C, "seen.entry, 192 + 256)?", "seen.entry, 192)?"),
    "card-reach": ("absurd addresses", C, "{ if at < TOP { at } else { fail .NotMapped(at) } }", "{ at }"),
    "card-one-lane": ("trap with one lane", C, "(w.lanes > 1 || card.trap)", "w.lanes > 1"),
    "card-window-end": ("bytes behind the code", C, WINDOW, WINDOW.replace("at - b.at <= b.bytes - bytes && ", "")),
    "card-window-write": ("blocks for reading only", C, WINDOW, WINDOW.replace(" && (w.writable || !write)", "")),
    "card-window-owner": ("contexts side by side", C, WINDOW, WINDOW.replace("w.owner == owner && ", "")),
    "card-cache-exact": ("cached bytes stay", C, "        for a in std.num.max(l.at, from)..std.num.min(end, to) { got[a - from] = l.bytes[a - l.at] }\n", "        if l.at == from && end == to { got = l.bytes.clone() }\n"),
    "card-cache-bytes": ("cached bytes stay", C, "const LINE: u64 = 128", "const LINE: u64 = 1"),
    "card-cache-shared": ("cached bytes stay", C, "if l.cache != cache || l.at >= to || end <= from { continue }", "if l.at >= to || end <= from { continue }"),
    "card-cache-grows": ("cached bytes stay", C, "        if l.at <= from && to <= end { whole = true }\n", ""),
    "card-obeys-always": ("flush without the descriptor", C, "if card.obeys_descriptor { std.bytes.load_u32_le(descriptor, 28) } else { 0 }", "std.bytes.load_u32_le(descriptor, 28)"),
    "card-always-ordered": ("late output", C, "if card.ordered { while", "if true { while"),
    "memory-no-growth": ("memory keeps its bytes", C, "            c.bytes.append_move(move more)\n", "            let _ = more.len()\n"),
    "memory-forgets": ("memory keeps its bytes", C, "            let more: Vec<u8> = [0xa5 for _ in std.num.min(c.bytes.len(), needed)..needed]\n", "            c.bytes.clear()\n            let more: Vec<u8> = [0xa5 for _ in 0..needed]\n"),
    "fill-any-time": ("partial fill", R, "    if !(phase is .Filling) { fail .TooEarly(phase) }\n", ""),
    "stopped-is-clean": ("stopped behind the fence", R, "e.fault.is_some() || e.front is .Hung(_)", "e.fault.is_some()"),
    "deliver-to-all": ("contexts side by side", R, "{ if e.owner == bell.owner { e.ring(bell) } }", "{ e.ring(bell) }"),
    "release-stays-mapped": ("bytes of the allocation before", R, "    for (_, b) in blocks.all() { r.memory.unmap(t.owner, b) }\n", ""),
    "program-blocks": ("answers with blocks", A, 'if args[0] == "blocks" { return .Some(table(p)) }', 'if args[0] == "blocks" { return .None }'),
    "program-code": ("answers with inputs", A, '"code" => .Code, ', ""),
    "program-q": ("answers with inputs", A, '"q" => .Q', '"q" => .X'),
    "program-x": ("answers with inputs", A, '"x" => .X, ', ""),
    # New in v3, one for each repair. The first two undo it. The third gives memory back early by another way than `release-complete`.
    "share-unrounded": ("stack share", P, "stack_total(units, each) / units / 0x8000 * 0x8000", "each"),
    "stack-no-limit": ("stack limit", P, "    if all >= 64 * STACK_LIMIT { fail .StackTooLarge }\n", ""),
    "abandon-frees": ("giving up", H, ABANDON, ABANDON.replace("= .Quarantined(.Abandoned)", "= if h.jobs[i].phase is .Complete { .Released } else { .Quarantined(.Abandoned) }")),
    # New in v4: a fault is taken for ours although the die, the context or the generation is another. v3 notices none of them.
    "fault-any-die": ("fault of another die", H, FAULTED, "if r.source.owner.context == t.owner.context && r.source.owner.generation == t.owner.generation && r.health"),
    "fault-any-context": ("fault of another context", H, FAULTED, "if r.source.owner.die == t.owner.die && r.source.owner.generation == t.owner.generation && r.health"),
    "fault-any-generation": ("fault of another generation", H, FAULTED, "if r.source.owner.die == t.owner.die && r.source.owner.context == t.owner.context && r.health"),
}
assert len(MUTANTS) == 126
# New in v4, and only the large explorations can tell. v3 does not notice the first two. The third it notices by a missing end.
ONLY_EXPLORED = {
    "publish-unknown": ("interleavings", H, PUBLISHED, "    if h.jobs[0].phase is .Quarantined(.DoorbellUnknown) { return Output { ticket: Ticket { submission: 99, ..t }, bytes: [0xde, 0xad] } }\n" + PUBLISHED),
    # An abandoned submission no longer holds the allocation that the card still writes its output to.
    "abandon-lets-go": ("interleavings", H, ABANDON, "    if at_card(h.jobs[i].phase) {\n        h.jobs[i].phase = .Quarantined(.Abandoned)\n        h.jobs[i].plan.blocks.out.backing += 1000\n    }\n"),
    "publish-frees": ("interleavings", H, "    h.jobs[i].phase = .Published\n", "    h.jobs[i].phase = .Released\n"),
}
# New in v4, for release.sh: what it was comparing, and the edit. v3 passes with all four.
STOPPED = '    b.push_str("card stopped: ${r.engines[0].front}\\n")\n'
PROGRAMS = {
    "lose-no-reason": ("lose dequant 257", A, STOPPED, ""),
    "lose-one-more": ("lose dequant 257", A, STOPPED, STOPPED + '    b.push_str("fence arrived\\n")\n'),
    "rehearse-no-ticket": ("rehearse dequant 1", A, '    b.push_str("$t\\n")\n', '    b.push_str("MISSING_TICKET\\n")\n'),
    "rehearse-early": ("rehearse dequant 1", A, "doorbell answered: fence arrived ${r.poll(t)?}, ${r.host.phase(t)?}", "doorbell answered: fence arrived true, Phase.Complete"),
}
# Everything else fails by an assertion.
BECAUSE = {
    "detach-all": REFUSED,
    "attach-once-per-die": REFUSED,
    "poll-zero": REFUSED,
    # The assertion is in the helper `completed`, and Blood has other words for that.
    "release-stays-mapped": "assertion_failed in submission:submission.completed ",
    "card-ring-far": "integer_overflow in submission:submission.Engine.ring ",
    "card-header-bound": "integer_overflow in submission:submission.Engine.command ",
    "card-data-bound": "integer_overflow in submission:submission.Engine.command ",
    "card-reach": "integer_overflow in submission:submission.Engine.start ",
    "memory-no-growth": "bounds_check in submission:submission.Memory.read ",
}
EXPLORED = {
    "lost-goes-on": "interleavings",
    "detach-forgets": "interleavings",
    "admit-busy": "interleavings",
    "release-complete": "interleavings with a trap",
    "rang-unknown-armed": "interleavings",
    "admit-quarantined": "interleavings",
    "abandon-frees": "interleavings",
}
# Where the exploration has to stop, for those that one rule names.
UNREAD = "assert !f.wrong.contains(UNREAD)"
RULE = {"release-complete": UNREAD, "abandon-frees": UNREAD, "publish-unknown": "assert !f.wrong.contains(OTHER)",
        "abandon-lets-go": "assert !f.wrong.contains(LOOSE)", "publish-frees": "assert !f.wrong.contains(SKIPPED)"}
COUNT = "    h.generation += 1\n"
# What must not count: name, named test, edit, and why not.
NO_CATCH = [
    ("a change without effect", "contexts and numbers", (H, COUNT, COUNT + "    // The same.\n"), "the named test did not fail"),
    ("a fault that another test finds", "stack sizes", MUTANTS["lost-goes-on"][1:], "the named test did not fail"),
    ("a trap where an assertion should fail", "doorbell in the wrong place", MUTANTS["card-ring-far"][1:], "the named test failed for another reason"),
    ("a build that fails", "contexts and numbers", (H, COUNT, "    h.generation += true\n"), "not every test ran to its end"),
    ("a test without end", "contexts and numbers", (H, COUNT, "    while h.generation < 0xffffffff { h.generation = (h.generation + 2) & 0xffff }\n"), "not every test ran to its end"),
]
HEAD = re.compile(r"^submission\.(.*) \(depth \d+, \w+\) \w+$")
COUNTS = re.compile(r"^(?:ok )?listed=0 picked=(\d+) executed=(\d+) passed=(\d+) failed=(\d+) skipped=(\d+) refused=(\d+)$", re.M)
PLACE = re.compile(r"\b(submission/\w+\.blood):(\d+)")
told = threading.Lock()


def digest(data): return hashlib.sha256(data).hexdigest()


def tree(d, edit=None, explorations=True):
    """A copy of the workspace with one edit, and an empty home and cache beside it."""
    run = d / "run"
    run.mkdir()
    for name in ("home", "cache", "tmp"): (d / name).mkdir()
    shutil.copy(INPUTS / "workspace.blood", run)
    for name in ("dispatch", "sm37", "submission"): shutil.copytree(INPUTS / name, run / name)
    if edit:
        file, old, new = edit
        path = run / "submission" / file
        text = path.read_text()
        assert text.count(old) == 1 and old != new, f"{text.count(old)} places in {file} for {old!r}"
        path.write_text(text.replace(old, new))
    if not explorations:
        path = run / "submission/interleavings_tests.blood"
        text, cut = re.subn(r'\ntest "interleavings[^"]*" \{\n.*?\n\}\n', "\n", path.read_text(), flags=re.S)
        assert cut == 2
        path.write_text(text)
    return run


def test(run, args, seconds, limit): return command(run, ["blood", "test", "--timeout", str(seconds), *args], limit)


def command(run, words, limit):
    """Exit status, or None past the limit, and everything it printed. Ends the whole group either way."""
    d = run.parent
    env = {**os.environ, "HOME": str(d / "home"), "XDG_CACHE_HOME": str(d / "cache"), "TMPDIR": str(d / "tmp"), "BLOOD_NO_VERDICT_CACHE": "1"}
    with open(d / "out", "w+b") as out:
        p = subprocess.Popen(words, cwd=run, env=env, stdin=subprocess.DEVNULL,
                             stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        try: rc = p.wait(limit)
        except subprocess.TimeoutExpired: rc = None
        try: os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        p.wait()
        out.seek(0)
        return rc, out.read().decode("utf-8", "replace")


def failures(output):
    """Test and reason, with the two values if Blood compared some. A test that ran out of time or was not built has
    another word there than `fail`."""
    lines = output.splitlines() + ["", ""]
    found = {}
    for i, line in enumerate(lines[:-2]):
        if not (m := HEAD.match(line)) or not lines[i + 1].startswith("  fail "): continue
        more = lines[i + 2]
        values = f": {more}" if " != " in more and not HEAD.match(more) else ""
        found[m[1]] = lines[i + 1][7:] + values
    return found


def verdict(rc, output, total, wanted, because):
    """None if the named test failed as it should, or why this does not count."""
    counts = COUNTS.findall(output)
    if rc is None: return "past the time limit"
    if len(counts) != 1: return "no result"
    picked, executed, passed, failed, skipped, refused = map(int, counts[0])
    found = failures(output)
    if (picked, executed, passed + failed, skipped, refused) != (total, total, total, 0, 0) or failed != len(found) or rc != (failed > 0):
        return "not every test ran to its end"
    if wanted not in found: return "the named test did not fail"
    return None if because in found[wanted] else "the named test failed for another reason"


def say(row, output, ok):
    with told:
        print("CASE " + json.dumps({**row, "ok": ok}), flush=True)
        if not ok: print(output[-3000:], flush=True)
    return ok


def variant(name, wanted, because, args, total, limit):
    start = time.monotonic()
    explorations = wanted.startswith("interleavings")
    with tempfile.TemporaryDirectory(prefix="variant.") as d:
        run = tree(Path(d), (MUTANTS | ONLY_EXPLORED)[name][1:], explorations)
        rc, output = test(run, args, 300 if explorations else 100, limit)
        found = failures(output)
        why = found.pop(wanted, None)
        # The text of the assertion, which Blood gives only by number.
        place = PLACE.search(why or "")
        line = (run / place[1]).read_text().splitlines()[int(place[2]) - 1].strip() if place else None
    against = verdict(rc, output, total, wanted, because)
    if against is None and explorations and RULE.get(name, line) != line: against = "another rule"
    row = {"variant": name, "wanted": wanted, "why": why, "line": line, "also": sorted(found), "rc": rc, "s": round(time.monotonic() - start, 1)}
    return say(row if against is None else {**row, "against": against}, output, against is None)


def passes(name, args, total):
    """The unchanged sources."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="control.") as d: rc, output = test(tree(Path(d)), args, 300, 600)
    ok = rc == 0 and [tuple(map(int, c)) for c in COUNTS.findall(output)] == [(total, total, total, 0, 0, 0)]
    return say({"control": name, "passed": total if ok else None, "rc": rc, "s": round(time.monotonic() - start, 1)}, output, ok)


def refuses(name, wanted, edit, reason):
    with tempfile.TemporaryDirectory(prefix="control.") as d: rc, output = test(tree(Path(d), edit), ["--exact", "-k", wanted], 5, 100)
    against = verdict(rc, output, 1, wanted, ASSERTED)
    return say({"must not count": name, "wanted": wanted, "against": against, "rc": rc}, output, against == reason)


def released(name=None, against="PASS submission"):
    """All of release.sh, unoptimized. With an edit it has to stop at the lines in question, after all tests passed."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="program.") as d:
        run = tree(Path(d), PROGRAMS[name][1:] if name else None)
        for file in ("release.sh", "dispatch.sha256", "expected.sha256", "parts.sha256"): shutil.copy(INPUTS / file, run)
        # The list that release.sh starts with has to be about the edited sources.
        every = sorted(p for p in run.rglob("*") if p.is_file())
        (run / "inputs.sha256").write_text("".join(f"{digest(p.read_bytes())}  {p.relative_to(run).as_posix()}\n" for p in every))
        rc, output = command(run, ["bash", "release.sh", "--dev"], 600)
    lines = output.splitlines()
    tested = [tuple(map(int, c)) for c in COUNTS.findall(output)] == [(63, 63, 63, 0, 0, 0)]
    if name:
        wanted = f"{PROGRAMS[name][0]} does not say what it should:"
        ok = rc == 1 and tested and wanted in lines and against not in lines
        row = {"program": name, "stopped at": wanted if wanted in lines else None}
    else:
        ok = rc == 0 and tested and lines[-1] == against
        row = {"control": "release.sh", "passed": 63 if ok else None}
    return say({**row, "rc": rc, "s": round(time.monotonic() - start, 1)}, output, ok)


def main():
    listed = (INPUTS / "inputs.sha256").read_bytes()
    names = dict(line.split("  ")[::-1] for line in listed.decode().splitlines())
    assert {p.relative_to(INPUTS).as_posix() for p in INPUTS.rglob("*") if p.is_file()} == {*names, "inputs.sha256"}
    for name, hashed in names.items(): assert digest((INPUTS / name).read_bytes()) == hashed, name
    print(f"inputs {digest(listed)}\ncampaign.py {digest(Path(__file__).read_bytes())}", flush=True)
    every = list(MUTANTS)
    workers = 3
    match sys.argv[1:]:
        case ["control"]:
            tests = sorted({wanted for wanted, *_ in MUTANTS.values()} | set(EXPLORED.values()))
            jobs = [(passes, "all", [], 63), *((passes, t, ["--exact", "-k", t], 1) for t in tests), *((refuses, *case) for case in NO_CATCH)]
        case ["explorations"]:
            jobs = [(variant, n, t, ASSERTED, [], 63, 600) for n, t in [*EXPLORED.items(), *((n, v[0]) for n, v in ONLY_EXPLORED.items())]]
        case ["program"]:
            jobs = [(released,), *((released, n) for n in PROGRAMS)]
            # Each starts with a check of all sources, which takes more than 500 MB. Three at once are too much for 1.5 GB.
            workers = 2
        case ["named", *chosen]:
            jobs = [(variant, n, MUTANTS[n][0], BECAUSE.get(n, ASSERTED), ["--exact", "-k", MUTANTS[n][0]], 1, 100) for n in chosen or every]
        case [shard, of]:
            assert 0 <= int(shard) < int(of)
            jobs = [(variant, n, MUTANTS[n][0], BECAUSE.get(n, ASSERTED), [], 61, 300) for n in every[int(shard)::int(of)]]
        case _: sys.exit(64)
    with concurrent.futures.ThreadPoolExecutor(workers) as pool: results = list(pool.map(lambda job: job[0](*job[1:]), jobs))
    print(f"{sum(results)}/{len(results)} as expected", flush=True)
    sys.exit(not results or not all(results))


main()
