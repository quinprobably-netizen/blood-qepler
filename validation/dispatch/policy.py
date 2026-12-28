"""Compare the fixed launch policy to the pinned CUDA 11.4 occupancy calculation."""
import argparse
import collections
import hashlib
from pathlib import Path

POINTS = {
    (1, 4), (32, 255), (33, 255), (257, 255), (297, 214), (288, 225),
    (257, 192), (256, 192), (257, 168), (257, 169), (1024, 64), (1024, 65), (1024, 9)
}


def round_up(n, size):
    return -(-n // size) * size


def measure(path):
    counters = collections.Counter()
    decisions = {}
    digest = hashlib.sha256()
    # Require exactly one comparison, in order, for every legal pair.
    cases = ((threads, regs) for threads in range(1,1025) for regs in range(4,256))
    with path.open("rb") as rows:
        for (n, r), line in zip(cases, rows, strict=True):
            digest.update(line)
            threads, regs, occupied, low, allocated, high = map(int, line.split())
            if (n, r) != (threads, regs) or low < 0 or high < low or occupied != allocated:
                raise ValueError(f"inconsistent oracle row for {n} {r}")
            allowed = high > 0
            decisions[n,r] = allowed
            counters["tested"] += 1
            counters["admit"] += allowed
            counters["capacity_changed_verdict"] += (low > 0) != allowed
            warps = round_up(n,32)//32
            per_warp = round_up(r*32,256)
            block_test = per_warp * round_up(warps,4)
            values = (n*r, warps*32*r, warps*per_warp, block_test)
            for name, count in zip(("lanes", "warps", "rounded_warps", "partitions"), values):
                prediction = count <= 65536
                counters[name + "_false_yes"] += prediction and not allowed
                counters[name + "_false_no"] += allowed and not prediction
            if occupied != warps*per_warp or (n,r) in POINTS:
                print(f"threads={n} regs={r} assigned={occupied} checked={block_test} fits={allowed}")
            if occupied != warps*per_warp:
                raise ValueError("register allocation disagrees")
    print("SHA256", digest.hexdigest())
    for key, value in sorted(counters.items()):
        print(key, value)
    if (counters["partitions_false_yes"] or counters["partitions_false_no"] or
        counters["capacity_changed_verdict"] or not counters["lanes_false_yes"]):
        raise ValueError("register policy and CUDA occupancy disagree")
    return decisions


def compare(decisions, path, *, subset=False):
    """Accept a smaller set only when explicitly requested for boundary probes."""
    seen = set()
    digest = hashlib.sha256()
    with path.open("rb") as test:
        for number, row in enumerate(test, 1):
            digest.update(row)
            n, r, admitted = map(int, row.split())
            if (n, r) not in decisions:
                raise ValueError(f"unknown pair {n} {r} on line {number}")
            if (n,r) in seen or admitted not in (0,1) or bool(admitted) != decisions[n,r]:
                raise ValueError(f"wrong or duplicate verdict {n} {r} {admitted}")
            seen.add((n,r))
    if not POINTS.issubset(seen):
        raise ValueError(f"missing boundaries {sorted(POINTS-seen)}")
    # Each observed key was unique and in the reference above.
    if not subset and len(seen) != len(decisions):
        raise ValueError(f"incomplete comparison: {len(seen)} of {len(decisions)} decisions")
    print("Blood SHA256", digest.hexdigest())
    mode = "subset" if subset else "exhaustive"
    print("matched Blood decisions", len(seen), "of", len(decisions), mode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", type=Path)
    parser.add_argument("--blood", type=Path)
    parser.add_argument("--subset", action="store_true",
                        help="allow only a boundary sample of the --blood decisions")
    args = parser.parse_args()
    if args.subset and not args.blood:
        parser.error("--subset requires --blood")
    reference = measure(args.rows)
    if args.blood:
        compare(reference, args.blood, subset=args.subset)
