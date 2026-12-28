"""Expand the printed PTX across both grids, then compare all slots and outputs to scalar.c."""
from hashlib import sha256
from pathlib import Path
import json
import struct
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import oracle
import ptx_check as ptx
import vectors
from validate_host import invoke, require


def record(plan):
    """Tape of 1,024 relative byte triples, then two absolute byte offsets per thread."""
    triples = bytearray()
    addresses = bytearray()
    writers = {}
    for i in range(plan.trips):
        w, x = 1088*i//plan.trips, 4096*i//plan.trips
        for half, byte, value in plan.products:
            triples.extend(struct.pack("<III", w+half, w+byte, x+value))
    require(len(triples) == 12*1024, "instruction coverage")
    for block in range(plan.m//2):
        work = ptx.trace(plan, block)
        first = len(addresses)//8
        for w, x in work.inputs:
            addresses.extend(struct.pack("<II", w, x))
        for index, order in work.stores.items():
            require(index not in writers, "multiple writers")
            writers[index] = tuple(first+t for t in order)
    require(sorted(writers) == list(range(plan.m*13)), "missing output")
    require(len(addresses) == 8*(plan.m//2)*32*(plan.k//1024), "lane count")
    return triples+addresses, writers


def validate(ref, plan, term_exe, tapes, packed, original):
    program, writers = tapes
    count, elements = plan.k//1024, plan.m*13
    lanes = plan.m//2*32*count
    n = 4*elements
    require(len(original) == n*(count+1), "scalar output size")
    data = bytes(program)+packed
    raw = invoke(term_exe, [str(count)], data)
    require(len(raw) == 4*lanes, "wrong number of slot values")
    for offset, value in ((0, 1088), (4,1088), (8,4096), (12*1024,1), (12*1024+4, 0xfffffff0)):
        altered = data[:offset]+struct.pack("<I", value)+data[offset+4:]
        invoke(term_exe, [str(count)], altered, 2)
    for bad in (data[:-1], data+b"!"):
        invoke(term_exe, [str(count)], bad, 2)
    words = struct.unpack(f"<{lanes}I", raw)
    expected = struct.unpack(f"<{elements*(count+1)}I", original)
    result = bytearray(n)
    for i, indices in writers.items():
        partials = [words[t] for t in indices]
        for p, value in enumerate(partials):
            require(value == expected[p*elements+i], (p, i, hex(value), hex(expected[p*elements+i])))
        struct.pack_into("<I", result, 4*i, oracle.fold(partials))
    require(original[-n:] == result, "different final result bits")
    for index in range(lanes):
        if index % 16 >= 13:
            require(words[index] == words[(index//16)*16+12], ("invalid duplicate slot", index))
    return dict(ptx=sha256(ref).hexdigest(), products=sha256(program[:12288]).hexdigest(),
                addresses=sha256(program[12288:]).hexdigest(), slots=sha256(raw).hexdigest(),
                y=sha256(result).hexdigest(), lanes=lanes, discarded=lanes-elements*count,
                partials=elements*count, outputs=elements, scalar=sha256(original).hexdigest(),
                packed_bytes_per_load=plan.width, weight_loads=plan.weight_loads,
                vector_loads=plan.activation_loads, malformed_tapes=7)


def check(scalar, term_exe, paths):
    require(len(paths) == 2, "expect two emissions")
    reports = []
    for count in (2,8):
        w, x = vectors.make(count)
        packed = w+x
        baseline = invoke(scalar, [str(count)], packed)
        pair = []
        for folder in paths:
            code = (Path(folder)/f"q8_fused{count}.ptx").read_bytes()
            plan = ptx.decode(code.decode("ascii"), count)
            pair.append(validate(code, plan, term_exe, record(plan), packed, baseline))
        require([p["packed_bytes_per_load"] for p in pair] == [2,4], "expected narrow then wide")
        for key in ("products","addresses","slots","y","lanes","outputs"):
            require(pair[0][key] == pair[1][key], "changed "+key)
        reports.append(dict(panels=count, halfword=pair[0], word=pair[1]))
    return reports


if __name__ == "__main__":
    print(json.dumps(check(sys.argv[1],sys.argv[2],sys.argv[3:]), indent=2, sort_keys=True))
