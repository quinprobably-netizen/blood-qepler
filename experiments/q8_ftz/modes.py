"""Check mode-specific instruction words, whole reductions, packed halves and their joins."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent/"q8/independent"), str(HERE.parent/"q8/oracle")]
import audit_q8 as machine
import check
import expected
from sources import SHAPES

CUTS = {2: [(3328, 3328), (3405, 3251)], 8: [(512, 333), (423, 422)]}
PINNED = ROOT / "evidence/q8"
# The digest of the listing of all 18 images, which reference.sh makes twice.
LISTING = "ef3f239efd0e40d15c7da44d94d967b653c1541a5178b5a4c75f46ccea9f3768"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path, symbol, panels, flush):
    """Use two ELF readers. Reject a mixed program before running the arithmetic model."""
    require(path.is_file() and not path.is_symlink(), "missing or linked image")
    image = machine.parse_cubin(path, symbol)
    require(not image.errors and image.entry == symbol, f"{symbol}: invalid ABI {image.errors}")
    regs, code, reads, exits = check.abi(path.read_bytes(), symbol)
    require(regs == image.regcount_shinfo and code == image.text_bytes, "ELF readers disagree")
    require(tuple(image.exit_offsets) == exits and tuple(image.s2r_ctaid_offsets) == reads, "exit or CTA offset")
    require(len(image.fadd_words) == 4 * (panels - 1)
            and all(active == flush for _, _, active in image.fadd_words), f"{symbol}: wrong arithmetic mode")
    return image


def delta(gradual, flushed):
    """Only bit 47 of each FADD can differ. Check scheduling words, padding and operands too."""
    allowed = bytearray(gradual.text_bytes)
    for off, _, active in gradual.fadd_words:
        require(not active, "delta baseline is already flushing")
        allowed[off+5] ^= 0x80
    require(allowed == flushed.text_bytes, f"{gradual.entry}: unexpected machine code delta")
    return len(gradual.fadd_words)


def cut(data, panels, total, first, n):
    require(len(data) == panels*total*16 and 0 <= first < first+n <= total, "bad slice")
    return b"".join(data[(k*total+first)*16:(k*total+first+n)*16] for k in range(panels))


def expectations(part, fours, panels):
    """Host binary32 results, independent of the instruction interpreter's integer addition."""
    require(len(part) == 16*fours*panels, "wrong panel size")
    return tuple(expected.ordered(part, fours, panels, flush)[0] for flush in (False, True))


def count_different(a, b):
    require(len(a) == len(b) and len(a) % 4 == 0, "unpaired words")
    return sum(x != y for x, y in zip(struct.iter_unpack("<I", a), struct.iter_unpack("<I", b), strict=True))


def read_all(directory, pins):
    require(sha256(pins.read_bytes()).hexdigest() == LISTING,
            "another image listing")
    entries = [line.split("  ") for line in pins.read_text().splitlines()]
    expected_names = {s+tail+".cubin" for s in SHAPES for tail in ("", "_ftz")}
    require(len(entries) == 18 and {n for _, n in entries} == expected_names, "expected exactly 18 images")
    require({p.name for p in directory.glob("*.cubin")} == expected_names, "missing or extra file")
    for digest, name in entries:
        path = directory/name
        require(path.is_file() and not path.is_symlink() and sha256(path.read_bytes()).hexdigest() == digest,
                f"{name}: digest mismatch")
    result = {}
    for base, (panels, _) in SHAPES.items():
        pair = []
        for flush in (False, True):
            symbol = base + ("_ftz" if flush else "")
            pair.append(read(directory/(symbol+".cubin"), symbol, panels, flush))
        count = delta(*pair)
        if base.startswith("q8_panels"):
            original = read(PINNED/f"m{panels}_flush.cubin", base, panels, True)
            require(original.text_bytes == pair[1].text_bytes, "new name changed FTZ instructions")
        print(f"{base} {count} arithmetic bits, same control words and register operands", file=sys.stderr)
        result[base] = pair
    return result


def run(image, part, n, extra):
    """Enforce geometry before executing an unguarded whole two-panel image."""
    require(extra >= 0 and (not extra or not image.entry.startswith("q8_panels2")), "unguarded oversubscription")
    blocks = -(-n//256) + extra
    result = machine.execute_decoded_cubin(image, part, n*16, grid_x=blocks)
    require(result.ok and result.part_intact and result.part_guard_ok and result.out_guard_ok
            and result.r1_preserved_all_threads and not result.oob_loads and not result.oob_stores
            and not result.duplicate_stores, f"{image.entry}: {result.error or 'guard or register'}")
    require(result.max_reg+1 == image.regcount_shinfo and result.vectors_written == n
            and result.threads_run == 256*blocks, "wrong coverage or registers")
    require(result.last_block_writes == (0 if extra else (n-1)%256+1), "tail overrun")
    return result.output


def verify(directory, pins):
    images = read_all(directory, pins)
    summary = []
    for panels, cuts in CUTS.items():
        key = f"q8_panels{panels}"
        _, n = SHAPES[key]
        corpora = []
        for a, b in zip(check.frozen(panels, False), check.frozen(panels, True), strict=True):
            require(a[:2] == b[:2], "different input bits for the two modes")
            corpora.append((a[0], a[1], (a[2], b[2])))
        adversarial = machine.make_adversarial_corpus(panels, n)[0]
        corpora.append(("arithmetic edges", adversarial, expectations(adversarial, n, panels)))
        for label, part, wants in corpora:
            changed = count_different(*wants)
            if label == "arithmetic edges":
                require(changed > 0, "test is insensitive to FTZ")
            for mode in (0,1):
                want = wants[mode]
                got = run(images[key][mode], part, n, 0)
                require(got == want, f"{key} {label} whole mismatch")
                for first, second in cuts:
                    require(first+second == n, "incomplete cut")
                    chunks = []
                    for start, count in ((0, first), (first, second)):
                        image = images[f"q8_slice{panels}_{count}"][mode]
                        local = cut(part, panels, n, start, count)
                        out = run(image, local, count, 0)
                        require(out == want[start*16:(start+count)*16], f"{image.entry}: slice mismatch")
                        if label == "arithmetic edges":
                            require(run(image, local, count, 1) == out, f"{image.entry}: surplus block")
                        chunks.append(out)
                    require(b"".join(chunks) == got, "joined bits differ")
            summary.append(dict(panels=panels, case=label, words=4*n, different=changed,
                                input=sha256(part).hexdigest(), gradual=sha256(wants[0]).hexdigest(),
                                flushed=sha256(wants[1]).hexdigest()))
    return summary


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: modes.py CUBIN_DIR PINNED_IMAGES.sha256")
    print(json.dumps(verify(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
