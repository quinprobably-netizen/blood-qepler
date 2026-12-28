#!/usr/bin/env python3
"""Break one rule at a time and see that a named test notices. Each variant builds from nothing in its own sandbox.

  mutants.py               all of them. 10 to 20 seconds each, and about 60 for those that run faults.sh
  mutants.py 0 8           the first eight
  mutants.py --here        without test.sh's sandbox, for a machine that already runs this in one
  mutants.py --keep DIR    leave every variant in DIR, which is made here
  mutants.py --list        only see that every edit still fits the source
MIB is 1000 here if it is not set, since the widths need more than test.sh allows by default.
A variant that does not compile, or that another test catches, counts as a failure here.
"""
import os, re, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
Q8 = HERE.parent / "q8"
OWN = "experiments/q8bind"


def native(file, name): return f"blood test {OWN}/bind/{file}_tests.blood --engine native --timeout 60 -k '{name}'"
def run_test(name): return native("run", name), name
def served(name): return native("serve", name), name
def host(name): return f"blood test {OWN}/bind/host_tests.blood --engine vm --timeout 60 -k '{name}'", name
def pair(name): return f"blood build --dev q8worker.main -o ./program && blood build --dev q8fake.main -o ./q8input && {OWN}/faults.sh ./program ./q8input ./cases", name


def widths(edit="true"): return f"{edit} && {OWN}/steps.sh --widths", "widths of the C functions"


C, R, G, W, M, F, I, S, T = ("bind/launch.c", "bind/run.blood", "bind/geometry.blood", "bind/rows.blood", "bind/meet.blood",
                             "bind/fault.blood", "bind/image.blood", "bind/serve.blood", "two.sh")
CUTS, CALLS = run_test("cuts"), run_test("the calls of one request")
EARLY, LATE = run_test("every call before the launch can fail"), run_test("every call from the launch on can fail")
HOLLOW, COPY = run_test("a success that brings nothing"), run_test("a copy that leaves out one byte")
SECOND, FIRST, STRAY = (run_test("a second read of the result that is not complete"), run_test("a first read of the result that is not complete"),
                        run_test("a kernel that writes elsewhere or too little"))
PLACE, FITS, HEADER = run_test("addresses that cannot be right"), run_test("a die that does not fit"), run_test("registers count as in the CUDA header")
ALONE, BAD = run_test("nothing starts without the other half"), run_test("a bad request makes no call")
LATCH, WAITING, BEFORE = (run_test("run latches after the last release and never asks again"),
                          run_test("latched while waiting for the other half"), run_test("latched before the first request"))
DOUBT, TAKEN = host("an image that fits and also says something else"), host("registers of a block")
IMAGE, WANTS, CODES = host("every image is its reference, and no other bytes are"), host("every image wants the launch it gets"), host("statuses that need a new process")
ROWS, HALVES, LINE = host("rows come from the whole reduction only"), host("two halves of one reduction on two dies"), host("one spelling of a line")
CAN_BE, RECORDS, ORDER = host("a die that can be there and a digest that is one"), host("an image that does not fit its launch"), host("no image reaches the driver before it fits")
TOLD = run_test("the first fault is told before anything more is given back")
BETWEEN, NOTHING_HELD = run_test("latched by the partner between two releases"), run_test("latched by the partner with nothing held")

PARAMS = "{&part_cell, &out_cell}"
TAIL = "block_x, block_y, block_z, 0, NULL, params, NULL)"
ADMIT = "    q8.admit(device, slice, part, out, call) catch { q8.InvalidLaunch { why } => fail refused(.Launch, why) }\n"
GRID = "        grid: launch.grid\n"
MORE = "        grid: [launch.grid[0] + 1, 1, 1]\n"
READ_BACK = 'if h.read(role, frame)? != frame { fail refused(.Write(role), "the copy did not arrive") }'
FIRST_COPY, SECOND_COPY = "h.read(.Out, framed(.Out, filled(bytes, STALE ^ 0xffffffff).view_of()).view_of())?", "h.read(.Out, first.view_of())?"
START = "framed(.Out, filled(bytes, POISON).view_of())"
SHARE, WARPS = "((32 * each.to_u64() + 255) / 256 * 256)", "    let warps = (threads.to_u64() + 31) / 32\n"
IMAGE_BYTE = ("q8/image.blood", "0x2c14000000", "0x2c15000000")
NO_CUTS = ("fake/inputs.blood", "pub fn known() -> Vec<Known> {\n", "pub fn known() -> Vec<Known> {\n    if true { return [] }\n")

# What breaks, how to see it, then (file, old, new) for every edit.
ALL = [
    ("both parameters share a cell", CUTS, (C, PARAMS, "{&part_cell, &part_cell}"), (C, "out_cell = out;", "out_cell = out;\n    (void)out_cell;")),
    ("values where addresses of cells belong", CUTS, (C, PARAMS, "{(void *)(uintptr_t)part_cell, (void *)(uintptr_t)out_cell}")),
    ("result before panels", CUTS, (C, PARAMS, "{&out_cell, &part_cell}")),
    ("a 32-bit cell", CUTS, (C, PARAMS, "{&narrow, &out_cell}"), (C, "    void *params[]", "    static uint32_t narrow[2];\n    narrow[0] = (uint32_t)part_cell;\n    void *params[]")),
    ("shared memory", CUTS, (C, TAIL, "block_x, block_y, block_z, 16, NULL, params, NULL)")),
    ("another stream", CUTS, (C, TAIL, "block_x, block_y, block_z, 0, (CUstream)params, params, NULL)")),
    ("extra as well", CUTS, (C, TAIL, "block_x, block_y, block_z, 0, NULL, params, params)")),
    ("extra instead", CUTS, (C, TAIL, "block_x, block_y, block_z, 0, NULL, NULL, params)")),
    ("grid and block exchanged", CUTS, (C, "(uintptr_t)function, grid_x, grid_y, grid_z,", "(uintptr_t)function, block_x, grid_y, grid_z,"), (C, "block_x, block_y, block_z, 0", "grid_x, block_y, block_z, 0")),
    # The process and its latch.
    ("a latched process is asked again", BEFORE, (R, "    if cuda.quarantined() { fail latched() }", "    if false { fail latched() }")),
    ("a fault does not latch", LATCH, (R, "if fault.quarantined { cuda.quarantine() }", "")),
    ("latched before the releases", LATCH, (R, "    give_back(mut held, mut troubles)\n", "    if held.unsure { cuda.quarantine() }\n    give_back(mut held, mut troubles)\n")),
    ("no look at the latch before the launch", WAITING, (R, "    if cuda.quarantined() { fail refused(.Launch, LATCHED) }\n", "")),
    ("releases in a latched process", WAITING, (R, "    if !latched && h.kernel == .Ended { return false }", "    if h.kernel == .Ended { return false }")),
    ("the latch is looked at once for all releases", BETWEEN, (R, "    let latched = cuda.quarantined()\n", "    let latched = false\n")),
    ("the partner latched and the fault does not say so", NOTHING_HELD, (R, "quarantined: held.unsure || cuda.quarantined() }", "quarantined: held.unsure }")),
    # Before the context.
    ("any ordinal", BAD, (R, 'if ordinal < 0 { fail refused(.Check, "expected an ordinal from 0") }', "")),
    ("a device that nobody named", HOLLOW, (R, 'if number < 0 { fail refused(.Device, "no device came back") }', "")),
    ("an attribute without a value", HOLLOW, (R, 'if value < 0 { fail refused(.Qualify, "attribute $which has no value") }\n    value.to_u32()', "if value < 0 { return 0xffffffff }\n    value.to_u32()")),
    ("any device", FITS, (R, "minor: h.attribute(number, cuda.COMPUTE_CAPABILITY_MINOR)?", "minor: 7")),
    ("one of two block limits", FITS, (R, "std.num.min(h.attribute(number, cuda.MAX_THREADS_PER_BLOCK)?, h.attribute(number, cuda.MAX_BLOCK_DIM_X)?)", "h.attribute(number, cuda.MAX_THREADS_PER_BLOCK)?")),
    ("no grid limit", FITS, (R, "grid_limit: h.attribute(number, MAX_GRID_DIM_X)?", "grid_limit: 65535")),
    ("no register limit", FITS, (R, "if block_registers(q8.BLOCK, job.geometry.registers) > registers {", "if false {")),
    ("registers as version 3 counted them", FITS, (G, WARPS, ""), (G, "(warps + 3) / 4 * 4 * " + SHARE, "threads.to_u64() * each.to_u64()")),
    ("registers in steps of one", TAKEN, (G, SHARE, "(32 * each.to_u64())")),
    ("registers in steps of 128", HEADER, (G, SHARE, "((32 * each.to_u64() + 127) / 128 * 128)")),
    ("warps one by one", HEADER, (G, "(warps + 3) / 4 * 4", "warps")),
    ("a warp that is not full is none", HEADER, (G, "(threads.to_u64() + 31) / 32", "threads.to_u64() / 32")),
    ("limits only once the context is open", FITS, (R, "    let _ = rehearsed(device, job.slice, .Qualify)?\n", "")),
    ("an image that nobody compares with its launch", ORDER, (R, "    fits_image(geometry, rehearsed(any, slice, .Check)?)?\n", "    let _ = any\n")),
    ("its own die may be anywhere", FITS, (R, "    can_be(ready) catch { Mismatch { why } => fail refused(.Qualify, why) }\n", "")),
    # What is held.
    ("a null context", HOLLOW, (R, "if context == 0 { fail h.nothing(.Open) }", "")),
    ("a null module", HOLLOW, (R, "if module == 0 { fail h.nothing(.Load) }", "")),
    ("a null function", HOLLOW, (R, "if function == 0 { fail refused(.Find, NULL) }", "")),
    ("a null allocation", HOLLOW, (R, "if address == 0 { fail h.nothing(.Allocate(role)) }", "")),
    ("nothing came back, and that is certain", HOLLOW, (R, "    h.unsure = true\n    refused(step, NULL)", "    refused(step, NULL)")),
    ("overlapping allocations", PLACE, (R, "if wraps || h.blocks.any({ b => address < b.address + b.bytes && b.address < address + bytes }) {", "if wraps {")),
    ("guards may overlap", PLACE, (R, "address < b.address + b.bytes && b.address < address + bytes", "address + GUARD < b.address + b.bytes && b.address + GUARD < address + bytes")),
    ("no look at the end of the address space", PLACE, (R, "let wraps = bytes > std.u64.MAX - address", "let wraps = bytes == 0")),
    ("an impossible address is kept and freed", PLACE, (R, "        h.unsure = true\n        fail refused(.Allocate(role), if wraps", "        h.unsure = true\n        h.blocks.push(Block { role, address, bytes })\n        fail refused(.Allocate(role), if wraps")),
    ("a failed release is certain", CODES, (F, "| .Free(_) | .Unload | .Close", "| .Unload | .Close")),
    ("911 is like any other", CODES, (F, " || code == 911", "")),
    ("the binding's own refusal is the driver's", CODES, (R, '    if code == cuda.NOT_CALLED { return refused(step, "the binding made no call") }\n', "")),
    # Copies, the other half, and the launch.
    ("no read back before the launch", COPY, (R, READ_BACK, "let _ = h.read(role, frame)?")),
    ("nobody asks for the other half", ALONE, (R, "    if job.half {\n", "    if false {\n")),
    ("a whole reduction asks for one", run_test("whole reductions ask nobody"), (R, "    if job.half {\n", "    if true {\n")),
    ("any other half will do", ALONE, (R, "agree(ready, other) catch { Mismatch { why } => fail refused(.Meet, why) }", "let _ = other")),
    ("no half is one", ALONE, (W, "slice.count.to_u64() * out_bytes(slice) != whole_bytes(slice)?", "slice.count.to_u64() * out_bytes(slice) > whole_bytes(slice)?")),
    ("a block too many, stopped by q8.admit", CALLS, (R, GRID, MORE)),
    ("a block too many, and no q8.admit", CALLS, (R, GRID, MORE), (R, ADMIT, "    let _ = (device, slice, part, out)\n")),
    ("exchanged addresses", CALLS, (R, "value: launch.args[0] }, q8.Cell { bytes: 8, value: launch.args[1]", "value: launch.args[1] }, q8.Cell { bytes: 8, value: launch.args[0]")),
    ("a failed launch did not start", LATE, (R, "    h.kernel = .MayRun\n", "")),
    ("a negative status is a success", LATE, (R, "if code != 0 { fail blame(", "if code > 0 { fail blame(")),
    ("no wait after a failed launch", LATE, (R, "if h.kernel == .MayRun && !cuda.quarantined() {", "if false {")),
    ("releases after a failed wait", LATE, (R, "            h.kernel = .Lost\n            fail blame(mut h, .Wait, code)", "            h.kernel = .Ended\n            fail blame(mut h, .Wait, code)")),
    ("what is kept is certain", LATE, (R, "    h.unsure = true\n    note(mut troubles, refused(step, if", "    note(mut troubles, refused(step, if")),
    ("a failed load is certain", EARLY, (F, "step is .Open | .Load |", "step is .Open |")),
    # The result.
    ("no look at the rows afterwards", STRAY, (R, 'if h.read(.Part, sent)? != sent { fail refused(.Verify, "the rows or a guard changed") }', "let _ = h.read(.Part, sent)?")),
    ("no look at the result's guards", STRAY, (R, "if first != framed(.Out, data.view_of()) {", "if false {")),
    ("no look for lanes nobody wrote", STRAY, (R, "if lane & 0x7fc00000 == 0x7f800000 && lane & 0x3fffff != 0 {", "if false {")),
    ("both reads start alike", SECOND, (R, SECOND_COPY, FIRST_COPY)),
    ("the second copy is the opposite of the first copy", SECOND, (R, SECOND_COPY, "h.read(.Out, flipped(framed(.Out, filled(bytes, STALE ^ 0xffffffff).view_of()).view_of()).view_of())?")),
    ("both reads of version 3", SECOND, (R, FIRST_COPY, f"h.read(.Out, {START}.view_of())?"), (R, SECOND_COPY, f"h.read(.Out, flipped({START}.view_of()).view_of())?")),
    ("the first copy could be a result", FIRST, (R, FIRST_COPY, f"h.read(.Out, {START}.view_of())?")),
    ("the reads are not compared", SECOND, (R, 'if first != again { fail refused(.Verify, "a copy came back short") }', "let _ = again")),
    # Releases.
    ("nobody hears why before the releases", TOLD, (R, "    if troubles.len() == 0 { Partner.failing(trouble) }\n", "")),
    ("the partner hears of every trouble", TOLD, (R, "    if troubles.len() == 0 { Partner.failing(trouble) }\n", "    Partner.failing(trouble)\n")),
    ("nobody hears of a buffer that stays", TOLD, (R, "=> note(mut troubles, blame(mut h, step, code)) }", "=> troubles.push(blame(mut h, step, code)) }")),
    ("nobody hears of a module that stays", TOLD, (R, "=> note(mut troubles, blame(mut h, .Unload, code)) }", "=> troubles.push(blame(mut h, .Unload, code)) }")),
    ("nobody hears of a context that stays", TOLD, (R, "=> note(mut troubles, blame(mut h, .Close, code)) }", "=> troubles.push(blame(mut h, .Close, code)) }")),
    ("the module stays", CALLS, (R, "            cuda.unload_module(h.module) catch { cuda.Refused { code } => note(mut troubles, blame(mut h, .Unload, code)) }\n", "")),
    ("the context stays", CALLS, (R, "            cuda.destroy_context(h.context) catch { cuda.Refused { code } => note(mut troubles, blame(mut h, .Close, code)) }\n", "")),
    # Rows.
    ("a contiguous part of the buffer", CUTS, (W, "whole[k * step + from..k * step + from + width]", "whole[k * width + from..k * width + from + width]")),
    ("die 0's rows for both", CUTS, (W, "16 * slice.from.to_u64()", "0 * slice.from.to_u64()")),
    ("a buffer that is long enough", ROWS, (W, "whole.len() != whole_bytes(slice)?", "whole.len() < whole_bytes(slice)?")),
    # The image.
    ("a wrong pin", IMAGE, (I, "bc121980", "bc121981")),
    ("any reference will do", IMAGE, (I, "pin.0 == entry && ", "")),
    ("another entry", WANTS, (G, "if g.entry != .Some(launch.symbol.clone()) {", "if false {")),
    ("another block", WANTS, (G, "if g.block != .Some(launch.block) {", "if false {")),
    ("one parameter more", WANTS, (G, "g.params.len() == launch.args.len() && g.area == .Some(16)", "g.area == .Some(16)")),
    ("a larger parameter area", WANTS, (G, " && g.area == .Some(16)", "")),
    ("parameters at other offsets", WANTS, (G, "offset: launch.offsets[i], bytes: 8", "offset: 8 * i.to_u32(), bytes: 8")),
    ("shared memory in the image", WANTS, (G, "if g.shared != 0 {", "if false {")),
    ("shared sizes that add up to nothing", RECORDS, (G, "std.u64.saturating_add(g.shared, size)", "std.u64.wrapping_add(g.shared, size)")),
    ("code without bytes", RECORDS, (G, '(is_info || name.starts_with(".text."))', "is_info")),
    ("records without bytes", RECORDS, (G, '(is_info || name.starts_with(".text."))', 'name.starts_with(".text.")')),
    ("a record that is cut off", RECORDS, (G, "if bytes > records.len() - at - 4 { fail refused(.Check, CUT) }", "if bytes > records.len() - at - 4 { return }")),
    ("bytes behind the last record", RECORDS, (G, "if records.len() - at < 4 { fail refused(.Check, CUT) }", "if records.len() - at < 4 { return }")),
    ("two blocks", RECORDS, (G, "if g.block.is_some() { fail refused(.Check, AGAIN) }", "")),
    ("two areas", RECORDS, (G, "if g.area.is_some() { fail refused(.Check, AGAIN) }", "")),
    ("a block of zeros does not count", DOUBT, (G, "if g.block.is_some() {", "if g.block.is_some() && g.block != .Some([0, 0, 0]) {")),
    ("an area of zero does not count", DOUBT, (G, "if g.area.is_some() {", "if g.area.is_some() && g.area != .Some(0) {")),
    ("a block with something behind it", DOUBT, (G, "0x10 => {\n                if bytes != 12 {", "0x10 => {\n                if bytes < 12 {")),
    ("a parameter with something behind it", DOUBT, (G, "0x17 => {\n                if bytes != 12 {", "0x17 => {\n                if bytes < 12 {")),
    ("an area in any form", DOUBT, (G, "if format != 3 {", "if false {")),
    ("a record in any form", DOUBT, (G, "if format == 0 || format > 4 {", "if false {")),
    ("two entries", DOUBT, (G, 'if g.entry.is_some() { fail refused(.Check, "the image has more than one entry") }', "")),
    ("two lists of records", DOUBT, (G, 'if owner.is_some() { fail refused(.Check, "the image has more than one list of records") }', "")),
    ("records for another entry", DOUBT, (G, "if owner != g.entry {", "if false {")),
    ("a name that nobody can read", DOUBT, (G, 'fail refused(.Check, "a section of the image has no readable name")', "continue")),
    # Two halves, and the line that says so.
    ("one die will do", HALVES, (M, "if a.domain == b.domain && a.bus == b.bus && a.device == b.device {", "if false {")),
    ("the bus alone names a die", HALVES, (M, "a.domain == b.domain && a.bus == b.bus && a.device == b.device", "a.bus == b.bus")),
    ("any input", HALVES, (M, "a.input != b.input || ", "")),
    ("any two slices", HALVES, (M, "if halves != [one, other] && halves != [other, one] {", "if false {")),
    ("any PCI address", CAN_BE, (M, "if !there {", "if false {")),
    ("a device number too many", CAN_BE, (M, "r.device <= 0x1f", "r.device <= 0x20")),
    ("a bus number too many", CAN_BE, (M, "r.bus <= 0xff ", "r.bus <= 0x100 ")),
    ("a domain below 0", CAN_BE, (M, "r.domain >= 0 && ", "")),
    ("any text is a digest", CAN_BE, (M, "if !digest {", "if false {")),
    ("a digest of any length", CAN_BE, (M, "let digest = r.input.len() == 64", "let digest = true")),
    ("a digest in capitals", CAN_BE, (M, "(b >= 'a' && b <= 'f')", "(b >= 'A' && b <= 'f')")),
    ("the other half may be anywhere", ALONE, (M, "    can_be(a)?\n    can_be(b)?\n", "")),
    ("only one of two is looked at", CAN_BE, (M, "    can_be(b)?\n", "")),
    ("a line may name any die", CAN_BE, (M, "    can_be(r) catch { Mismatch { .. } => return .None }\n", "")),
    ("another spelling of a line", LINE, (M, "if r.to_line() == line { .Some(move r) } else { .None }", ".Some(move r)")),
    # The worker program.
    ("a line without an end", served("a served half without its other half"), (S, "read_in_max(mut line, 1) catch { std.sys.IoError { .. } => return .None }\n        if n == 0 { return .None }", "read_in_max(mut line, 1) catch { std.sys.IoError { .. } => return .None }\n        if n == 0 { return (try line.to_str()).ok() }")),
    ("a fault that ends well", served("a served fault"), (S, 'eprintln("$trouble") }\n    3\n', 'eprintln("$trouble") }\n    0\n')),
    ("any number of arguments", served("a served request that is no good"), (S, "if args.len() != 4 {", "if args.len() < 4 {")),
    ("another spelling of a number", served("a served request that is no good"), (S, '    if "$n" != text { fail std.Malformed { at: 0 } }\n', "")),
    ("a quarantined worker waits for a request", served("a quarantined worker does not wait for a request"), (S, "    if cuda.quarantined() { return report(latched()) }\n", "")),
    ("more input than the request", served("a served half"), (S, "read_in_max(mut all, bytes - all.len())", "read_in_max(mut all, bytes + 4 - all.len())")),
    ("anything behind a whole reduction", served("a served whole reduction with more behind it"), (S, "    if !half && !at_end() { return refuse() }\n", "    let _ = half\n")),
    ("anything behind a whole reduction, from a pipe", pair("a line behind a whole reduction"), (S, "    if !half && !at_end() { return refuse() }\n", "    let _ = half\n")),
    ("a closed pipe ends the worker", pair("nobody reads the result"), (S, "    std.sys.Process.ignore_sigpipe()\n", "")),
    ("nobody has to hear READY", pair("nobody hears READY"), (S, '"${mine.to_line()}\\n").view_of()) catch { std.sys.IoError { .. } => return .None }', '"${mine.to_line()}\\n").view_of()) catch { std.sys.IoError { .. } => {} }\n        if true { return .Some(Ready { bus: mine.bus ^ 7, from: 512, fours: 333, ..mine.clone() }) }')),
    ("a full disk is a success", pair("a full disk"), (S, "write_out(text.view_of()) catch { std.sys.IoError { .. } => return 1 }", "write_out(text.view_of()) catch { std.sys.IoError { .. } => return 0 }")),
    # The caller.
    ("each worker hears itself", pair("cut 8 512 333"), (T, 'go "$d/in0" "$line"', 'ready1=$line && go "$d/in0" "$ready0"'), (T, 'go "$d/in1" "$ready0"', 'go "$d/in1" "$ready1"')),
    ("the halves in the wrong order", pair("cut 8 512 333"), (T, 'cat "$d/0" "$d/1" >', 'cat "$d/1" "$d/0" >')),
    ("any exit status", pair("a bad end after the result"), (T, ' || [ "$status0$status1" != 00 ]', "")),
    ("any digest", pair("another digest"), (T, '\\"sha256\\":\\"$(sha256sum < "$1" | cut -c 1-64)\\"}" ]', '\\"sha256\\":\\"${head#*sha256\\":\\"}" ]')),
    ("one worker holds the other's input", pair("one die twice"), (T, '>&"$5" 3>&- 4<&-', '>&"$5" 4<&-')),
    ("an input of any length", pair("a line behind the input"), (T, '[ "$(stat -c %s "$d/whole")" = "$bytes" ] || ', "true || ")),
    ("a refused input stays", pair("one vector more"), (T, """trap 'rm -rf -- "$d"' EXIT""", "true")),
    ("the file itself is sent", pair("an input that changes"), (T, 'head -c "$bytes" "$d/whole"', 'head -c "$bytes" "$whole"')),
    ("any READY from die 1", pair("the digest of something else"), (T, 'if ready 6 "$first" "$second" &&', 'if { ready 6 "$first" "$second" || true; } &&')),
    ("one address in both lines", pair("the other die in a line"), (T, ' && [ "$die0" != "$die" ]', "")),
    ("any numbers in READY", pair("a bus beyond the last"), (T, "((BASH_REMATCH[1] <= 0xffff && BASH_REMATCH[2] <= 0xff && BASH_REMATCH[3] <= 0x1f)) && ", "")),
    ("any library", pair("another library"), (T, 'refuse "this is only for the fake library"', "true")),
    ("a library by its text", pair("a text with the name in it"), (T, "nm -D --defined-only \"$library\" 2> /dev/null | grep ' T k80_fake_driver$' > /dev/null", 'grep -q k80_fake_driver "$library"')),
    ("a library in front of the fake", pair("a library in front"), (T, '[ -z "${LD_PRELOAD-}${LD_AUDIT-}" ] || refuse "LD_PRELOAD and LD_AUDIT can bring another library"\n', "")),
    ("a tool that nobody named", pair("cut 8 512 333"), (T, 'input=$(sha256sum < "$d/whole" | cut -c 1-64)', "input=$(sha256sum < \"$d/whole\" | awk '{print $1}')")),
    ("any limit", pair("READY_SECONDS=0"), (T, '[[ $limit =~ ^[1-9][0-9]{0,4}$ ]] || refuse "READY_SECONDS is not a whole number from 1 to 99999"\n', "")),
    ("no limit for the input", pair("die 0 does not read"), (T, 'timeout --foreground "$(left)" head', "head")),
    ("no limit for READY", pair("a hang before READY"), (T, 'read -r -t "$(left)" line', "read -r line")),
    ("no limit for GO", pair("no room for GO"), (T, "  until late; do\n", "  while true; do\n")),
    ("the input goes on after die 0 stopped", pair("die 1 is not asked for anything"), (T, "if prepare 3 && prepare 5 &&", "if { prepare 3 || within_limit; } && prepare 5 &&")),
    ("a worker without GO is waited for", pair("a hang before READY"), (T, 'if [ ! "$3" ]; then', "if false; then")),
    ("a worker without GO is left unnamed", pair("a hang on die 0 before READY"), (T, 'echo "two.sh: the worker of die $1 got no GO and has not ended. It is process $2" >&2; ', "")),
    ("the result of a worker without GO", pair("a hang on die 0 before READY"), (T, 'if [ "$go0" ]; then', "if true; then")),
    ("any cut", pair("cut 8 333 512"), (T, '*) refuse "no such cut" ;;', "*) bytes=108160 ;;")),
    # What the C functions are called with, in a development build.
    ("16 bits of the grid, in C", widths(), (C, "uint32_t grid_x, uint32_t grid_y", "uint16_t grid_x, uint32_t grid_y")),
    ("64 bits of the block, in Blood", widths(), (R, "block_y: u32, block_z: u32,", "block_y: u32, block_z: u64,"), (R, "call.block[2],", "call.block[2].to_u64(),")),
    ("64 bits of the flags, in the binding", widths("sed -i 's/fn init(flags: u32)/fn init(flags: u64)/' driver/cuda/cuda.blood")),
    ("the widths, as they are", (widths()[0], None)),
    # The writer in q8 changes a byte that no launch depends on. Only the digest can tell. The last one is the control.
    ("another image from q8", CALLS, IMAGE_BYTE),
    ("another image from q8, not compared", (CALLS[0], None), IMAGE_BYTE, (I, "if !pinned(entry, image.view_of()) {", "if false {")),
    # Tests that passed in version 4 without what they are about. Added at the end, so that the numbers above stay.
    ("another die named, and no process", pair("a hang before READY"), (T, 'the worker of die $1 got no GO and has not ended. It is process $2"', 'the worker of die 9 got no GO and has not ended."')),
    ("no cuts for the rows", (host("rows are the reviewer")[0], "rows are the reviewer's"), NO_CUTS),
    ("no cuts for run", CUTS, NO_CUTS),
    ("one cut between processes", pair("all four cuts"), ("fake/main.blood", "for cut in known() { ", "for cut in known() { if cut.first != 512 { continue }\n                    ")),
    ("nobody waits for READY from die 1", pair("the coordinator is killed"), (T, 'if ready 6 "$first" "$second" &&', 'if false && ready 6 "$first" "$second" &&')),
]


def edited(d, title, edits):
    """A copy of both directories with the edits in it."""
    # Not reference and the like, which tree.sh does not take either.
    shutil.copytree(HERE, d / "own", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(Q8, d / "q8", ignore=shutil.ignore_patterns("oracle", "reference", "__pycache__"))
    for name, old, new in edits:
        path = d / name if name.startswith("q8/") else d / "own" / name
        text = path.read_text()
        if text.count(old) != 1: sys.exit(f"{title}: {text.count(old)} places in {name}")
        path.write_text(text.replace(old, new))


def run(d, here, number, title, how, *edits):
    command, wanted = how
    edited(d, title, edits)
    env = {"MIB": "1000", **os.environ, "SRC": f"{d}/own", "Q8": f"{d}/q8"}
    if here:
        for name in ("home", "cache", "tmp"): (d / name).mkdir()
        subprocess.run(["bash", HERE / "tree.sh", d / "tree"], env=env, check=True)
        env |= {"HOME": f"{d}/home", "XDG_CACHE_HOME": f"{d}/cache", "TMPDIR": f"{d}/tmp"}
        steps = ["bash", f"{d}/tree/{OWN}/steps.sh"]
    else:
        steps = ["bash", HERE / "test.sh", d / "run"]
    done = subprocess.run([*steps, "bash", "-c", command], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    failed = re.findall(r"^\w+\.(.*) \(depth \d+, \w+\) \w+\n  fail ", done.stdout, re.M) + re.findall(r"^FAILED (.*), in ", done.stdout, re.M)
    ok = done.returncode == 0 if wanted is None else done.returncode != 0 and wanted in failed
    print(f"{'ok ' if ok else 'BAD'} {number:2} {title}: " + ("runs" if wanted is None else ", ".join(failed) or (done.stdout.strip().splitlines() or ["no output"])[-1]), flush=True)
    if not ok: print(done.stdout[-1500:])
    return ok


def main():
    words, keep, here, only_list = sys.argv[1:], None, False, False
    if "--keep" in words:
        at = words.index("--keep")
        keep = Path(words[at + 1]).resolve()
        keep.mkdir()
        del words[at:at + 2]
    if "--here" in words: words.remove("--here"); here = True
    if "--list" in words: words.remove("--list"); only_list = True
    first, last = [int(w) for w in words] or (0, len(ALL))
    results = []
    for number in range(first, min(last, len(ALL))):
        title, how, *edits = ALL[number]
        if only_list:
            for name, old, _ in edits:
                count = ((HERE.parent if name.startswith("q8/") else HERE) / name).read_text().count(old)
                if count != 1: print(f"BAD {number} {title}: {count} places in {name}")
                results.append(count == 1)
        elif keep:
            (keep / str(number)).mkdir()
            results.append(run(keep / str(number), here, number, title, how, *edits))
        else:
            with tempfile.TemporaryDirectory(prefix="q8bind-mutant.", dir=None if here else Path.home() / ".cache/tmp") as d:
                results.append(run(Path(d), here, number, title, how, *edits))
    print(f"{sum(results)}/{len(results)} {'edits fit' if only_list else 'as expected'}")
    sys.exit(not all(results))


main()
