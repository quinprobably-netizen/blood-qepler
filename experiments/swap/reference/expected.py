#!/usr/bin/env python3
"""Write a Blood test that compares `compile` with ptxas files, every byte.

  expected.py OUT.blood REFERENCE FIXTURE_DIR

REFERENCE is the frozen swap.cubin. Fixtures are called KERNEL.MASK.cubin. Expected bytes go into the test only.
"""
import sys
from pathlib import Path

out, ref, fixtures = map(Path, sys.argv[1:])
cases = [("swap", 33, ref.read_bytes())]
for p in sorted(fixtures.glob("*.cubin")):
    name, mask, _ = p.name.split("."); cases.append((name, int(mask), p.read_bytes()))
text = ["namespace swap", ""]
for i, (name, mask, data) in enumerate(cases):
    kind = "swap graph bytes" if i == 0 else f"swap fixture {i:02d}"
    text += [f'test "{kind}" {{', f'    let want: Vec<u8> = [{",".join(map(str, data))}]',
             f'    let got = compile(Program {{ symbol: "{name}", mask: {mask} }})?',
             f'    assert got.len() == {len(data)}', '    let b = got.view_of()',
             f'    for j in 0..{len(data)} {{ assert b[j] == want[j] }}', '}']
out.write_text("\n".join(text) + "\n")
print(f"{len(cases)} images, {sum(len(c[2]) for c in cases)} bytes")
