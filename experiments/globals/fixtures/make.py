#!/usr/bin/env python3
"""Write the .ptx of every fixture except global.ptx, which is the original example.

  python3 -IB make.py DIR            the fixtures
  python3 -IB make.py DIR NAME...    one probe per NAME, as the array and as the kernel

NVIDIA's files come from ptxas and cuobjdump 11.4.3 through checker/ptxas.sh DIR dump.
"""
import random, sys
from pathlib import Path


def source(kernel, array, words):
    n, out = len(words), "dst" if array == "out" else "out"   # a parameter would hide an array of its name
    return f""".version 7.4
.target sm_37
.address_size 64
.global .align 4 .u32 {array}[{n}] = {{{', '.join(map(str, words))}}};
.visible .entry {kernel}(.param .u64 {out})
{{
 .reg .b32 %r<4>; .reg .b64 %rd<6>;
 ld.param.u64 %rd1, [{out}];
 mov.u32 %r1, %tid.x;
 and.b32 %r1, %r1, {n - 1};
 mul.wide.u32 %rd2, %r1, 4;
 mov.u64 %rd3, {array};
 add.u64 %rd3, %rd3, %rd2;
 ld.global.u32 %r2, [%rd3];
 add.u64 %rd4, %rd1, %rd2;
 st.global.u32 [%rd4], %r2;
 ret;
}}
"""


where, probes = Path(sys.argv[1]), sys.argv[2:]
if probes:
    for i, name in enumerate(probes):
        (where / f"a{i:03}.ptx").write_text(source("kernel_zz", name, [1, 2]))
        (where / f"k{i:03}.ptx").write_text(source(name, "array_zz", [1, 2]))
    sys.exit()

rnd = random.Random(37)
words = lambda n: [rnd.getrandbits(32) for _ in range(n)]
for n in (1, 2, 4, 8, 16, 32, 64, 128, 256): (where / f"words{n}.ptx").write_text(source("lookup", "values", words(n)))
for file, kernel, array, contents in (
    ("zeros", "lookup", "values", [0] * 4),
    ("marks", "Look_Up$1", "$t", [0xFFFFFFFF, 0]),
    ("short", "k", "T", words(8)),
    ("array_out", "lookup", "out", words(2)),
    ("array_param", "lookup", "_param", words(2)),
    ("kernel_param", "_param", "values", words(2)),
    ("long", "k" * 1024, "_" + "9" * 1023, words(4)),
): (where / f"{file}.ptx").write_text(source(kernel, array, contents))
