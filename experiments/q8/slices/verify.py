#!/usr/bin/env python3
"""Run emitted slice images, instruction by instruction, on closed-up slice buffers. No GPU, driver or network.

  verify.py images DIR     every q8_slice*.cubin in DIR: bytes, ABI, both halves of all four cuts, too many blocks
  verify.py mutants DIR    damaged copies of them. Each must be refused for the expected reason

Decoder, arithmetic, inputs and expected digests are those in ../independent, pinned by hash below. Machine words are
decoded from the file itself. Nothing here comes from the Blood writer or from cuobjdump. Control words are not modelled.
"""
import hashlib, importlib.util, json, struct, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
INDEPENDENT = HERE.parent / "independent"
PINNED = {
    "audit_q8.py": "e9c57b642d344303",
    "challenge.py": "b0ea81ce5993a2ff",
    "manifest.json": "9b9c5c6ba1d8cbc6",
}
WHOLE = {2: 6656, 8: 845}
CUTS = {2: [(3328, 3328), (3405, 3251)], 8: [(512, 333), (423, 422)]}
SLICES = sorted({(panels, fours) for panels, cuts in CUTS.items() for cut in cuts for fours in cut})


class Bad(Exception):
    pass


def need(ok, text):
    if not ok: raise Bad(text)


def pinned(name):
    path = INDEPENDENT / name
    need(hashlib.sha256(path.read_bytes()).hexdigest().startswith(PINNED[name]), f"{name} is not the pinned revision")
    return path


def module(name):
    spec = importlib.util.spec_from_file_location(Path(name).stem, pinned(name))
    m = importlib.util.module_from_spec(spec); sys.modules[spec.name] = m; spec.loader.exec_module(m)
    return m


machine = module("audit_q8.py")
inputs = module("challenge.py")
expected = json.loads(pinned("manifest.json").read_text())["cases"]
sha = lambda b: hashlib.sha256(b).hexdigest()
blocks = lambda fours: -(-fours // 256)
symbol = lambda panels, fours: f"q8_slice{panels}_{fours}"
full = {panels: inputs.make_q8_panels_input(f"q8_{panels}panel") for panels in WHOLE}


def load(path, name):
    """Parse one file and check everything a launcher relies on."""
    try: image = machine.parse_cubin(path, name)
    except (KeyError, ValueError) as e: raise Bad(f"not an image of {name}: {e}")
    need(not image.errors, f"ABI: {image.errors}")
    need(image.reqntid == (256, 1, 1), f"ABI: blocks of {image.reqntid}")
    pointer = 0x21F404   # 8 bytes in the constant bank, to global memory aligned to 16
    need(image.param_cbank_size == 16 and sorted(image.kparams) == [(0, 0, pointer), (0, 1 | 8 << 16, pointer)], "ABI: parameters")
    need(image.const0_size == 0x150 and image.const0_all_zero and image.shared_bytes == 0 and image.shf_barriers == 0, "ABI: memory")
    need(len(image.fadd_words) == 4 * (int(name[8]) - 1) and not any(ftz for _, _, ftz in image.fadd_words), "additions")
    return image


def run(image, part, fours, grid, **where):
    """One launch over guarded buffers of exactly this slice. -> the result"""
    r = machine.execute_decoded_cubin(image, part, 16 * fours, grid_x=grid, **where)
    need(r.ok, f"{r.error} ({r.oob_loads} loads and {r.oob_stores} stores outside, guards {r.part_guard_ok} {r.out_guard_ok})")
    need(r.vectors_written == fours, f"{r.vectors_written} vectors written, not {fours}")
    need(r.max_reg + 1 == image.regcount_shinfo, f"uses R{r.max_reg}, metadata says {image.regcount_shinfo} registers")
    if grid == blocks(fours): need(r.last_block_writes == (fours - 1) % 256 + 1, f"last block wrote {r.last_block_writes}")
    return r.output


def halves(panels, fours):
    """Where this slice occurs: (cut, die, first vector)."""
    for first, second in CUTS[panels]:
        if fours == first: yield f"{first}_{second}", "dev0", 0
        if fours == second: yield f"{first}_{second}", "dev1", first


def check(image, panels, fours):
    """-> {(cut, die): result}"""
    grid, results = blocks(fours), {}
    for cut, die, first in halves(panels, fours):
        want = expected[f"q8_{panels}panel"]["dual_splits"][cut]
        part = inputs.q8_slice_panels_by_vectors(full[panels], WHOLE[panels], panels, first, fours)
        need(sha(part) == want[f"{die}_part_sha256"], "test input")
        for extra in (0, 1, 5):
            got = run(image, part, fours, grid + extra)
            need(sha(got) == want[f"{die}_out_sha256"], f"result differs from the manifest at grid {grid + extra}")
        results[cut, die] = got
    # Subnormals, overflow, ties and signed zeros, once across 4 GiB lines and once near the top of the address space.
    part, _ = machine.make_adversarial_corpus(panels, fours)
    want = machine.exact_oracle_reduce(part, fours, panels)
    high = 0xFFFF_FFFF_FFF0_0000
    for where in ({}, {"part_base": high - 0x200000, "out_base": high - 0x80000}):
        need(run(image, part, fours, grid, **where) == want, "result differs on the adversarial inputs")
    return results


def images(d):
    digests = dict(reversed(l.split()) for l in (HERE / "reference/reference.sha256").read_text().splitlines())
    found = sorted(p.stem for p in d.glob("q8_slice*.cubin"))
    need(found == sorted(symbol(*s) for s in SLICES), f"expected the seven slices, found {found}")
    results = {}
    for panels, fours in SLICES:
        path = d / f"{symbol(panels, fours)}.cubin"
        need(sha(path.read_bytes()) == digests[path.name], f"{path.name} differs from ptxas")
        image = load(path, path.stem)
        results |= {(panels, *k): v for k, v in check(image, panels, fours).items()}
        print(f"ok {path.stem}: {fours} vectors, {blocks(fours)} blocks, last {(fours - 1) % 256 + 1}, "
              f"stride {16 * fours}, safe at {blocks(fours) + 5} blocks, {path.stat().st_size} bytes equal to ptxas")
    for panels, cuts in CUTS.items():
        for cut in cuts:
            joined = b"".join(results[panels, f"{cut[0]}_{cut[1]}", die] for die in ("dev0", "dev1"))
            need(sha(joined) == expected[f"q8_{panels}panel"]["output_sha256"], f"{cut} do not join to the whole result")
            print(f"ok {panels} panels, {cut[0]} + {cut[1]}: joined {len(joined)} bytes equal the whole reduction")


# --- Can it fail? ---------------------------------------------------------------------------------------------------------

EXIT_PAST, NOP, IMMEDIATE = 0x180000000000003C, 0x85800000001C3C02, 0xFFFFFF << 23


def words(b, name, edit):
    """Apply `edit` to the list of (offset, word) of the code section. Metadata stays as it was."""
    at = b.index(struct.pack("<Q", 0x64C03C00089C0006)) - 8   # the first control word
    image = bytearray(b); code = {i: struct.unpack_from("<Q", b, at + i)[0] for i in range(0, (192 if name[8] == "2" else 512), 8)}
    for i, w in edit(code).items(): struct.pack_into("<Q", image, at + i, w)
    return bytes(image)


def bound(to): return lambda c: {i: w & ~(0x7FFFF << 23) | to << 23 for i, w in c.items() if w & ~(0x7FFFF << 23 | 0xFF << 10) == 0xB3601C00001C001D}
def loads(c): return [i for i, w in c.items() if i % 64 and w >> 52 == 0xC68]
def stride(to): return lambda c: {i: c[i] & ~IMMEDIATE | k * to << 23 for k, i in enumerate(loads(c))}
def unbounded(c): return {i: NOP for i, w in c.items() if i % 64 and w == EXIT_PAST}
def exchange(a, b): return lambda c: {loads(c)[a]: c[loads(c)[a]] & ~IMMEDIATE | c[loads(c)[b]] & IMMEDIATE, loads(c)[b]: c[loads(c)[b]] & ~IMMEDIATE | c[loads(c)[a]] & IMMEDIATE}
def flush(c): return {i: w | 1 << 47 for i, w in c.items() if i % 64 and w >> 56 == 0xE2}


def late_stack(c):
    """Load R1 after the early exit. Threads without a vector then leave without a stack pointer."""
    live = [i for i in sorted(c) if i % 64][:6]
    return dict(zip(live, [c[i] for i in live[1:]] + [c[live[0]]]))


def mutants(d):
    failed, n = [], 0
    def expect(label, text, act):
        nonlocal n; n += 1
        try: act(); got = "accepted"
        except Bad as e: got = str(e)
        ok = text in got; print(f"{'ok ' if ok else 'BAD'} {label}: {got[:150]}")
        if not ok: failed.append(label)
    def damaged(panels, fours, edit, metadata=True):
        name = symbol(panels, fours); f = d / "damaged.cubin"
        f.write_bytes(words((d / f"{name}.cubin").read_bytes(), name, edit))
        if metadata: return check(load(f, name), panels, fours)
        return check(machine.parse_cubin(f, name), panels, fours)
    for panels, fours in SLICES:
        n16, whole, name = 16 * fours, WHOLE[panels], symbol(panels, fours)
        expect(f"{name} untouched", "accepted", lambda: damaged(panels, fours, lambda c: {}))
        expect(f"{name} bound one too far", "guard", lambda: damaged(panels, fours, bound(fours + 1)))
        expect(f"{name} bound one short", "vectors written", lambda: damaged(panels, fours, bound(fours - 1)))
        expect(f"{name} bound of the whole", "guard", lambda: damaged(panels, fours, bound(whole)))
        expect(f"{name} no bound", "guard", lambda: damaged(panels, fours, unbounded, metadata=False))
        expect(f"{name} stride of the whole", "outside" if panels == 8 else "load", lambda: damaged(panels, fours, stride(16 * whole)))
        expect(f"{name} stride one vector short", "differs", lambda: damaged(panels, fours, stride(n16 - 16)))
        expect(f"{name} flushes subnormals", "additions", lambda: damaged(panels, fours, flush))
        expect(f"{name} flush seen by arithmetic", "adversarial", lambda: damaged(panels, fours, flush, metadata=False))
        expect(f"{name} stack pointer after the exit", "R1", lambda: damaged(panels, fours, late_stack, metadata=False))
        if panels == 8: expect(f"{name} panels 6 and 7 exchanged", "differs", lambda: damaged(panels, fours, exchange(6, 7)))
        cut, die, first = next(halves(panels, fours))
        rows = full[panels][16 * first:]   # what a caller has who forgot to close the slice up
        expect(f"{name} on the open buffer", "differs", lambda: need(
            sha(run(load(d / f"{name}.cubin", name), rows, fours, blocks(fours))) == expected[f"q8_{panels}panel"]["dual_splits"][cut][f"{die}_out_sha256"], "differs"))
        part = inputs.q8_slice_panels_by_vectors(full[panels], whole, panels, first, fours)
        old = machine.parse_cubin(HERE.parents[2] / f"evidence/q8/q8_panels{panels}.cubin", f"q8_panels{panels}")
        expect(f"q8_panels{panels} on {name}'s buffer", "outside", lambda: run(old, part, fours, blocks(fours)))
        for other in SLICES:
            if other != (panels, fours): expect(f"{symbol(*other)} as {name}", "not an image of", lambda: load(d / f"{symbol(*other)}.cubin", name))
    old = machine.parse_cubin(HERE.parents[2] / "evidence/q8/q8_panels2.cubin", "q8_panels2")
    expect("q8_panels2, 26 blocks", "accepted", lambda: run(old, full[2], 6656, 26))
    expect("q8_panels2, 27 blocks", "guard", lambda: run(old, full[2], 6656, 27))
    print(f"mutants: {n - len(failed)} of {n} judged as expected" + (f", WRONG: {failed}" if failed else ""))
    need(not failed, "the checker missed a mistake")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("images", "mutants"): print(__doc__); sys.exit(2)
    try: (images if sys.argv[1] == "images" else mutants)(Path(sys.argv[2]).resolve())
    except Bad as e: print("FAILED", " ".join(sys.argv[1:]), "-", e); sys.exit(1)
