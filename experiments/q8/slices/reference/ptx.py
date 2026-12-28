#!/usr/bin/env python3
"""Write the PTX for the seven slice kernels. Input to NVIDIA's ptxas only. The Blood writer never reads it.

  ptx.py DIR

A slice adds the panels of FOURS float4 vectors that lie closed up in one die's own buffer: panel k starts
k * FOURS * 16 bytes in. Every slice leaves when the vector index reaches FOURS, also when its last block is full.
"""
import sys
from pathlib import Path

SLICES = [(2, 3251), (2, 3328), (2, 3405), (8, 333), (8, 422), (8, 423), (8, 512)]


def ptx(panels, fours, name=None):
    name = name or f"q8_slice{panels}_{fours}"
    quad = lambda v: ", ".join(f"%{v}_{j}" for j in range(4))
    load = [f"    ld.global.v4.f32 {{{quad(f'p{k}')}}}, [%a4+{16 * fours * k}];" for k in range(panels)]
    add = [f"    add.rn.f32 %s_{j}, %{'p0' if k == 1 else 's'}_{j}, %p{k}_{j};" for k in range(1, panels) for j in range(4)]
    floats = ", ".join([f"%p{k}_<4>" for k in range(panels)] + ["%s_<4>"])
    return f"""// {panels} panels of {fours} float4 vectors, closed up. Launch: grid {-(-fours // 256)}, block 256. Written by ptx.py.
.version 7.4
.target sm_37
.address_size 64

.visible .entry {name}(
    .param .u64 .ptr .global .align 16 {name}_part,
    .param .u64 .ptr .global .align 16 {name}_out
)
.reqntid 256, 1, 1
{{
    .reg .pred %rest;
    .reg .b32 %r<4>;
    .reg .b64 %a<6>;
    .reg .f32 {floats};

    mov.u32 %r1, %ctaid.x;
    mov.u32 %r2, %tid.x;
    mad.lo.u32 %r3, %r1, 256, %r2;
    setp.ge.u32 %rest, %r3, {fours};
    @%rest ret;
    ld.param.u64 %a1, [{name}_part];
    ld.param.u64 %a2, [{name}_out];
    mul.wide.u32 %a3, %r3, 16;
    add.u64 %a4, %a1, %a3;
    add.u64 %a5, %a2, %a3;
""" + "\n".join(load + add) + f"""
    st.global.v4.f32 [%a5], {{{quad('s')}}};
    ret;
}}
"""


if __name__ == "__main__":
    d = Path(sys.argv[1])
    for panels, fours in SLICES: (d / f"q8_slice{panels}_{fours}.ptx").write_text(ptx(panels, fours))
    # The same text for 845 vectors has to assemble to the image that is already pinned as q8_panels8.
    (d / "q8_panels8.ptx").write_text(ptx(8, 845, "q8_panels8"))
