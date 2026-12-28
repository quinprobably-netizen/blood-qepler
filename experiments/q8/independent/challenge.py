#!/usr/bin/env python3
"""Independent CPU acceptance challenge suite for the expanded K80 tracks.

Covers:
  1. 64-lane swap (swap.ll / swap.cubin): warp-scheduled CPU reference with
     explicit BAR.SYNC semantics, static sm_37 cubin/ELF/SASS checks, and
     multi-block fixtures (1, 2, 3 blocks).
  2. Ordered FP32 Q8 panel sum: exact left-to-right
     FP32 accumulation for 2048x13x2048 (2 panels, 6656 float4s) and 260x13x8192
     (8 panels, 845 float4s, 77-vector last-block tail + guard canaries).
  3. Two-device partition & reassembly: independent two-session fake-driver
     lifecycle, fault injection, cross-device aliasing, guard checks, teardown,
     and partitioning for pointwise, whole-block swap, and Q8 output vectors.

Zero external dependencies (Python stdlib only). No giant blobs: all inputs
are derived deterministically from small integer/dyadic recipes.
No unseen candidates are signed off by this suite.
"""
from __future__ import annotations

import argparse
import dataclasses
import decimal
import hashlib
import importlib.util
import json
import math
import pathlib
import struct
import sys
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

U32 = struct.Struct("<I")
F32 = struct.Struct("<f")
F32X4 = struct.Struct("<4f")
U64 = struct.Struct("<Q")

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
DEFAULT_SWAP_CUBIN = REPO_ROOT / "experiments/swap/reference/swap.cubin"
MANIFEST_PATH = pathlib.Path(__file__).resolve().parent / "manifest.json"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def f32_round(value: float) -> float:
    val, = F32.unpack(F32.pack(value))
    if not math.isfinite(val):
        raise ValueError(f"non-finite FP32 value: {value!r}")
    return val


def f32_add_rn(a: float, b: float) -> float:
    # Exact IEEE-754 binary32 addition (RN, ties-to-even). Because binary64 has
    # 53 >= 2*24 + 1 significand bits, binary64 sum followed by binary32 pack
    # is free of double rounding for all finite binary32 operands.
    return f32_round(a + b)


def f32_add_directed(a: float, b: float, rounding: str) -> float:
    """Exact binary32 addition under a non-RN rounding mode (mutant helper)."""
    # Exact dyadic conversion of finite binary32 inputs via Decimal.from_float
    # (every finite IEEE-754 binary float has an exact finite decimal value).
    da = decimal.Decimal.from_float(a)
    db = decimal.Decimal.from_float(b)
    exact = da + db
    if exact == 0:
        if math.copysign(1.0, a) < 0 and math.copysign(1.0, b) < 0:
            return -0.0
        return -0.0 if rounding == "RD" and exact == 0 and (math.copysign(1.0, a) < 0 or math.copysign(1.0, b) < 0) else 0.0
    neg = exact < 0
    mag = -exact if neg else exact
    # Find floor(log2(mag)) exactly
    f_rn = abs(f32_round(float(exact)))
    # Normal range check (all challenge test values are normal or zero)
    exp = math.floor(math.log2(float(mag)))
    while decimal.Decimal(2) ** exp > mag:
        exp -= 1
    while decimal.Decimal(2) ** (exp + 1) <= mag:
        exp += 1
    ulp_exp = max(exp - 23, -149)
    ulp = decimal.Decimal(2) ** ulp_exp
    q_floor = int(mag // ulp)
    rem = mag - q_floor * ulp
    if rem == 0:
        q = q_floor
    elif rounding == "RZ":
        q = q_floor
    elif rounding == "RU":
        q = q_floor if neg else q_floor + 1
    elif rounding == "RD":
        q = q_floor + 1 if neg else q_floor
    else:
        raise ValueError(f"unsupported rounding mode: {rounding}")
    res = float(decimal.Decimal(q) * ulp)
    return -res if neg else res


def first_diff_u32(expected: bytes, actual: bytes) -> str:
    if len(expected) != len(actual):
        return f"length mismatch: expected {len(expected)} B, got {len(actual)} B"
    for off in range(0, len(expected), 4):
        if expected[off : off + 4] != actual[off : off + 4]:
            e, = U32.unpack_from(expected, off)
            a, = U32.unpack_from(actual, off)
            return f"u32[{off // 4}] (byte {off}): expected 0x{e:08x}, got 0x{a:08x}"
    return "identical"


def first_diff_f32(expected: bytes, actual: bytes) -> str:
    if len(expected) != len(actual):
        return f"length mismatch: expected {len(expected)} B, got {len(actual)} B"
    for off in range(0, len(expected), 4):
        if expected[off : off + 4] != actual[off : off + 4]:
            ef, = F32.unpack_from(expected, off)
            af, = F32.unpack_from(actual, off)
            eu, = U32.unpack_from(expected, off)
            au, = U32.unpack_from(actual, off)
            vec = (off // 4) // 4
            lane = (off // 4) % 4
            return (
                f"vec[{vec}].lane[{lane}] (float {off // 4}): "
                f"expected {ef!r} (0x{eu:08x}), got {af!r} (0x{au:08x})"
            )
    return "identical"


# =============================================================================
# DOMAIN A: 64-LANE SWAP (swap.ll / swap.cubin)
# =============================================================================

SWAP_BLOCK_LANES = 64
SWAP_WARP_LANES = 32
SWAP_SHARED_BYTES = 256  # 64 x i32


def swap_input_word(i: int) -> int:
    """Bijective 32-bit SplitMix32-style mix of index i (all lanes unique)."""
    x = ((i + 1) * 0x9E3779B1) & 0xFFFFFFFF
    x = ((x ^ (x >> 16)) * 0x85EBCA6B) & 0xFFFFFFFF
    x = ((x ^ (x >> 13)) * 0xC2B2AE35) & 0xFFFFFFFF
    x = (x ^ (x >> 16)) & 0xFFFFFFFF
    return x


def make_swap_input(num_blocks: int) -> bytes:
    if num_blocks <= 0:
        raise ValueError("num_blocks must be positive")
    n = num_blocks * SWAP_BLOCK_LANES
    return b"".join(U32.pack(swap_input_word(i)) for i in range(n))


def swap_reference_algebraic(inp: bytes, num_blocks: int) -> bytes:
    """Closed-form independent CPU oracle: out[i] = in[i ^ 33] per 64-lane block."""
    n = num_blocks * SWAP_BLOCK_LANES
    if num_blocks <= 0 or len(inp) != 4 * n:
        raise ValueError("swap input length must equal num_blocks * 64 * 4 bytes")
    words = [w for (w,) in U32.iter_unpack(inp)]
    out = [0] * n
    for b in range(num_blocks):
        base = b * SWAP_BLOCK_LANES
        for t in range(SWAP_BLOCK_LANES):
            out[base + t] = words[base + (t ^ 33)]
    return b"".join(U32.pack(w) for w in out)


def swap_warp_machine(
    inp: bytes,
    grid_x: int,
    block_x: int = 64,
    *,
    has_barrier: bool = True,
    schedule: str = "warp0_first",
    shfl_mask: int = 1,
    shared_xor: int = 32,
    block_shift: int = 6,
    shared_capacity: int = 64,
    private_shared: bool = True,
    reuse_stale_shared: bool = False,
    transpose_block_warp: bool = False,
) -> Tuple[bytes, List[str]]:
    """Warp-scheduled CPU execution model of swap.ll.

    Each block executes two 32-lane warps with explicit shared memory `tile`
    initialized to non-zero poison (or stale data from the previous CTA if
    `reuse_stale_shared=True`). Without `has_barrier`, adversarial warp
    schedules expose the missing BAR.SYNC 0 deterministically.
    Returns (output_bytes, violations).
    """
    n_in = len(inp) // 4
    in_words = [w for (w,) in U32.iter_unpack(inp)]
    out_words = [0xCCCCCCCC] * n_in
    violations: List[str] = []

    if block_x != 64:
        violations.append(f"launch_width_invalid:blockDim.x={block_x}")
    if grid_x <= 0:
        violations.append(f"grid_invalid:gridDim.x={grid_x}")
    if shared_capacity < 64:
        violations.append(f"shared_underallocated:{shared_capacity * 4}B")

    n_warps = max(1, (block_x + 31) // 32)
    shared_global: Optional[List[int]] = None
    prev_tile: Optional[List[int]] = None

    def run_stage_store(b: int, w: int, tile: List[int]) -> None:
        for lane in range(32):
            t = w * 32 + lane
            if t >= block_x:
                continue
            if transpose_block_warp:
                # Wrong warp-vs-block ordering: swap block and warp roles
                i = (b * 32) + (w * 64) + lane
            else:
                i = (b << block_shift) + t
            if i < 0 or i >= n_in:
                violations.append(f"oob_global_load:b={b},t={t},i={i}")
                val = 0xBAD010AD
            else:
                val = in_words[i]
            if t >= shared_capacity:
                violations.append(f"oob_shared_store:b={b},t={t},cap={shared_capacity}")
                tile[t % shared_capacity] = val
            else:
                tile[t] = val

    def run_stage_load_shfl_store(b: int, w: int, tile: List[int]) -> None:
        y_warp = [0] * 32
        active = [False] * 32
        for lane in range(32):
            t = w * 32 + lane
            if t >= block_x:
                continue
            active[lane] = True
            peer = t ^ shared_xor
            if peer < 0 or peer >= shared_capacity:
                violations.append(f"oob_shared_load:b={b},t={t},peer={peer},cap={shared_capacity}")
                y_warp[lane] = 0xBAD054AD
            else:
                y_warp[lane] = tile[peer]
        # Intra-warp butterfly shuffle: laneMask wraps mod 32 on hardware
        eff_mask = shfl_mask & 31
        for lane in range(32):
            if not active[lane]:
                continue
            t = w * 32 + lane
            src_lane = lane ^ eff_mask
            z = y_warp[src_lane] if active[src_lane] else 0xBAD058F1
            if transpose_block_warp:
                i = (b * 32) + (w * 64) + lane
            else:
                i = (b << block_shift) + t
            if i < 0 or i >= n_in:
                violations.append(f"oob_global_store:b={b},t={t},i={i}")
            else:
                out_words[i] = z

    if not private_shared:
        # Buggy global tile shared across all blocks, simulating concurrent CTAs
        shared_global = [0xDEAD0000 | t for t in range(shared_capacity)]
        for b in range(grid_x):
            for w in range(n_warps):
                run_stage_store(b, w, shared_global)
        for b in range(grid_x):
            for w in range(n_warps):
                run_stage_load_shfl_store(b, w, shared_global)
        return b"".join(U32.pack(w) for w in out_words), violations

    for b in range(grid_x):
        if reuse_stale_shared and prev_tile is not None:
            tile = list(prev_tile)
        else:
            tile = [0xDEAD0000 | ((b & 0xFF) << 8) | t for t in range(shared_capacity)]

        warp_order = list(range(n_warps))
        if schedule == "warp1_first":
            warp_order = list(reversed(warp_order))
        elif schedule not in ("warp0_first", "staggered_interleave", "lockstep_naive"):
            raise ValueError(f"unknown schedule: {schedule}")

        if has_barrier or schedule == "lockstep_naive":
            # Either genuine BAR.SYNC 0 or a naive lockstep simulator that hides
            # missing barriers by synchronizing all warps after STS.
            for w in warp_order:
                run_stage_store(b, w, tile)
            for w in warp_order:
                run_stage_load_shfl_store(b, w, tile)
        elif schedule == "staggered_interleave":
            # Warp 0 runs store+load+shfl+out before Warp 1 stores!
            run_stage_store(b, 0, tile)
            run_stage_load_shfl_store(b, 0, tile)
            for w in range(1, n_warps):
                run_stage_store(b, w, tile)
                run_stage_load_shfl_store(b, w, tile)
        else:
            # warp0_first or warp1_first without barrier: each warp completes
            # before the next warp begins.
            for w in warp_order:
                run_stage_store(b, w, tile)
                run_stage_load_shfl_store(b, w, tile)

        prev_tile = tile

    return b"".join(U32.pack(w) for w in out_words), violations


# Reference swap.cubin structural invariants (measured from CUDA 11.4.3 ptxas sm_37)
SWAP_CUBIN_EXPECTED_SIZE = 2216
SWAP_CUBIN_EXPECTED_SHA256 = "ce33dbc5b8fb3e6afccfcc9379b1c2bf40d5b600817350b7db8d8b9d88542226"
SWAP_EXPECTED_TEXT_WORDS = {
    0x00: 0x08B0A0A010A010C0,  # Control word 0
    0x20: 0x86400000129C0002,  # S2R R0, SR_CTAID.X
    0x28: 0x22000000101C1410,  # LOP32I.XOR R4, R5, 0x20
    0x30: 0xA1081400201C0001,  # IMAD R0, R0, 0x40, R5
    0x40: 0x08B8FCB08C8C10A0,  # Control word 1
    0x78: 0x7AE00000001C240A,  # STS [R9], R2
    0x80: 0x080000BC10DCDCB8,  # Control word 2
    0x88: 0x8540DC00001C0002,  # BAR.SYNC 0x0
    0x90: 0x7A600000001C181A,  # LDS R6, [R6]
    0x98: 0x78B803E7809C181E,  # SHFL.BFLY PT, R7, R6, 0x1, 0x1f
    0xA0: 0xE4800000001C101C,  # ST.E [R4], R7
    0xA8: 0x18000000001C003C,  # EXIT
}


def inspect_swap_cubin(data: bytes) -> List[str]:
    """Static ELF + sm_37 SASS structural verifier for swap cubin."""
    errors: List[str] = []
    if len(data) < 64 or data[:4] != b"\x7fELF":
        return ["not an ELF file"]
    if data[4] != 2 or data[5] != 1:
        errors.append(f"unexpected ELF class/endian: {data[4]}/{data[5]}")
    e_machine, = struct.unpack_from("<H", data, 18)
    e_flags, = struct.unpack_from("<I", data, 48)
    e_shoff, = struct.unpack_from("<Q", data, 40)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    if e_machine != 190:  # EM_CUDA
        errors.append(f"unexpected e_machine={e_machine} (expected 190 EM_CUDA)")
    if (e_flags & 0xFF) != 37:
        errors.append(f"unexpected sm arch in e_flags=0x{e_flags:08x} (expected sm_37)")
    if e_shoff + e_shnum * e_shentsize > len(data):
        return errors + ["section header table truncated"]
    shstr_base = e_shoff + e_shstrndx * e_shentsize
    shstr_off, shstr_sz = struct.unpack_from("<QQ", data, shstr_base + 24)
    shstr = data[shstr_off : shstr_off + shstr_sz]

    sections: Dict[str, dict] = {}
    for idx in range(e_shnum):
        base = e_shoff + idx * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_off, sh_size, sh_link, sh_info, sh_align, sh_es = (
            struct.unpack_from("<IIQQQQIIQQ", data, base)
        )
        end = shstr.index(0, sh_name)
        name = shstr[sh_name:end].decode("ascii", errors="replace")
        sections[name] = {
            "index": idx,
            "type": sh_type,
            "flags": sh_flags,
            "off": sh_off,
            "size": sh_size,
            "link": sh_link,
            "info": sh_info,
            "align": sh_align,
        }

    for req in (".text.swap", ".nv.shared.swap", ".nv.constant0.swap", ".nv.info.swap", ".nv.info"):
        if req not in sections:
            errors.append(f"missing required section {req}")
    if errors:
        return errors

    text_sec = sections[".text.swap"]
    shared_sec = sections[".nv.shared.swap"]
    const_sec = sections[".nv.constant0.swap"]
    info_sec = sections[".nv.info.swap"]

    barriers = (text_sec["flags"] >> 20) & 0x7F
    if barriers != 1:
        errors.append(f".text.swap SHF_BARRIERS={barriers} (expected 1)")
    regcount = (text_sec["info"] >> 24) & 0xFF
    if regcount != 12:
        errors.append(f".text.swap regcount={regcount} (expected 12)")
    if text_sec["size"] != 0xC0:
        errors.append(f".text.swap size=0x{text_sec['size']:x} (expected 0xc0)")

    if shared_sec["type"] != 8:  # SHT_NOBITS
        errors.append(f".nv.shared.swap type={shared_sec['type']} (expected 8 SHT_NOBITS)")
    if shared_sec["size"] != SWAP_SHARED_BYTES:
        errors.append(f".nv.shared.swap size=0x{shared_sec['size']:x} (expected 0x100)")
    if shared_sec["info"] != text_sec["index"]:
        errors.append(
            f".nv.shared.swap sh_info={shared_sec['info']} != .text.swap idx {text_sec['index']}"
        )

    if const_sec["size"] != 0x150:
        errors.append(f".nv.constant0.swap size=0x{const_sec['size']:x} (expected 0x150 for 2x u64 params)")

    # Verify key SASS instructions & scheduling control words
    text_bytes = data[text_sec["off"] : text_sec["off"] + text_sec["size"]]
    for off, expected_word in SWAP_EXPECTED_TEXT_WORDS.items():
        if off + 8 > len(text_bytes):
            errors.append(f".text.swap truncated before 0x{off:02x}")
            continue
        actual_word, = U64.unpack_from(text_bytes, off)
        if actual_word != expected_word:
            errors.append(
                f".text.swap+0x{off:02x}: expected 0x{expected_word:016x}, got 0x{actual_word:016x}"
            )

    # Verify .nv.info.swap contains CBANK_PARAM_SIZE=0x10 and instruction offsets 0x20, 0x98, 0xa8
    nvinfo = data[info_sec["off"] : info_sec["off"] + info_sec["size"]]
    words = [w for (w,) in U32.iter_unpack(nvinfo)]
    if 0x00101903 not in words:
        errors.append(".nv.info.swap missing EIATTR_CBANK_PARAM_SIZE=0x10 (0x00101903)")
    for tag, expected_val, label in (
        (0x00041D04, 0x20, "EIATTR_S2RCTAID_INSTR_OFFSETS=0x20"),
        (0x00042804, 0x98, "EIATTR_0x28(SHFL)_INSTR_OFFSETS=0x98"),
        (0x00041C04, 0xA8, "EIATTR_EXIT_INSTR_OFFSETS=0xa8"),
    ):
        found = any(
            words[k] == tag and k + 1 < len(words) and words[k + 1] == expected_val
            for k in range(len(words))
        )
        if not found:
            errors.append(f".nv.info.swap missing {label}")

    return errors


# =============================================================================
# DOMAIN B: ORDERED TWO- AND EIGHT-PANEL FP32 Q8 SUM
# =============================================================================

Q8_BLOCK_THREADS = 256
Q8_SHAPES = {
    "q8_2panel": {"m": 2048, "n": 13, "k": 2048, "panels": 2, "fours": 6656, "blocks": 26, "tail": 256},
    "q8_8panel": {"m": 260, "n": 13, "k": 8192, "panels": 8, "fours": 845, "blocks": 4, "tail": 77},
}


def q8_geometry(m: int, n: int, k: int) -> Tuple[int, int, int, int]:
    """Independent derivation of the geometry: (panels, fours, blocks, tail_active)."""
    if (m, n, k) not in {(2048, 13, 2048), (260, 13, 8192)}:
        raise ValueError(f"unsupported Q8 reference shape: {(m, n, k)}")
    if m % 4 != 0 or k % 1024 != 0:
        raise ValueError("shape violates float4/panel divisibility")
    panels = k // 1024
    fours = (m // 4) * n
    blocks = (fours + Q8_BLOCK_THREADS - 1) // Q8_BLOCK_THREADS
    tail_active = ((fours - 1) % Q8_BLOCK_THREADS) + 1
    return panels, fours, blocks, tail_active


def _q8_2panel_lane(i: int, c: int) -> Tuple[float, float]:
    """Exact binary32 2-panel recipe for vector i (0..6655), lane c (0..3).

    Lane c==3 carries a strictly monotonic vector key `(i + 1) + ((i % 15) + 1)/32`
    so all 6,656 float4 output vectors are mathematically guaranteed unique.
    """
    idx = 4 * i + c
    if c == 3:
        return (float(i + 1), ((i % 15) + 1) / 32.0)
    mode = i % 8
    if mode == 0:
        if c == 0:
            return (-0.0, -0.0)  # catches +0.0 accumulator init
        if c == 1:
            return (16777216.0, 1.0)  # RN -> 16777216.0, RU -> 16777218.0
        return (16777218.0, 1.0)  # RN -> 16777220.0, RZ/RD -> 16777218.0
    if mode == 1 and c == 0:
        return (-16777218.0, -1.0)  # RN -> -16777220.0, RZ/RU -> -16777218.0
    fp = (idx + 1) / 64.0
    p0 = (((idx * 5 + 1) % 251) - 125) / 8.0 + fp
    p1 = (((idx * 13 + 7) % 257) - 128) / 16.0 + 0.03125  # odd multiple of 1/32, never 0
    return (f32_round(p0), f32_round(p1))


def _q8_8panel_lane(i: int, c: int) -> Tuple[float, ...]:
    """Exact binary32 8-panel recipe for vector i (0..844), lane c (0..3).

    Every 16-vector period (hence every 256-vector block AND the 77-vector
    tail 768..844) exercises FP64 vs FP32, reverse, pairwise tree, even/odd
    unroll, all panel splits s=1..6, all adjacent panel swaps k=1..6, signed
    zero -0.0 preservation, RN tie-to-even vs RZ/RU/RD, and unique fingerprints.
    `fp = 4*(i + 1) + 0.125*(c + 1)` places every vector `i` in a disjoint
    4-unit interval so all 845 float4 output vectors are guaranteed unique.
    """
    B = 16777216.0  # 2^24: ULP=2.0, half-ULP=1.0
    idx = 4 * i + c
    fp = (i + 1) * 4.0 + (c + 1) * 0.125  # exact binary32 in [4.125, 3380.5]
    mode = i % 16
    if mode == 0:
        return (B, 1.0, -B, 1.0, 0.0, 0.0, 0.0, fp)
    if mode == 1:
        return (B, 1.0, -B, -1.0, 0.0, 0.0, 0.0, fp)
    if mode == 2:
        return (1.0, B, -B, 0.0, 0.0, 0.0, 0.0, fp)
    if mode == 3:
        return (B, 1.0, 1.0, -B, 0.0, 0.0, 0.0, fp)
    if mode == 4:
        return (0.0, B, 1.0, 1.0, -B, 0.0, 0.0, fp)
    if mode == 5:
        return (0.0, 0.0, B, 1.0, 1.0, -B, 0.0, fp)
    if mode == 6:
        return (0.0, 0.0, 0.0, B, 1.0, 1.0, -B, fp)
    if mode == 7:
        if c < 3:
            return (0.0, 0.0, 0.0, 0.0, B, 1.0, 1.0, -B)
        return (fp, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.125)
    if mode == 8:
        if c < 3:
            return (0.0, 0.0, 0.0, 0.0, B, 1.0, -B, -1.0)
        return (fp, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.25)
    if mode == 9:
        if c < 3:
            return (0.0, 0.0, 0.0, 0.0, 0.0, B, 1.0, -B)
        return (fp, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.375)
    if mode == 10:
        if c == 0:
            return (-0.0, -0.0, -0.0, -0.0, -0.0, -0.0, -0.0, -0.0)
        if c == 1:
            return (-0.0, 0.0, -0.0, -0.0, -0.0, -0.0, -0.0, -0.0)
        if c == 2:
            return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -0.0)
        return (fp, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.5)
    if mode == 11:
        if c == 0:
            return (16777216.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        if c == 1:
            return (16777218.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        if c == 2:
            return (-16777218.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return (fp, 0.0625, 0.0625, 0.125, 0.125, 0.0625, 0.0625, 0.125)
    # Modes 12..15: dense non-zero values across all 8 panels; c==3 anchors unique key in [4*(i+1), 4*(i+1)+1)
    if c == 3:
        key_k = i % 8
        return tuple(fp if k == key_k else 0.03125 for k in range(8))
    target_k = (i + c) % 8
    return tuple(
        f32_round((((idx * 7 + k * 29 + 1) % 251) - 125) / 16.0 + (fp if k == target_k else 0.03125))
        for k in range(8)
    )


def make_q8_panels_input(shape_name: str) -> bytes:
    """Build compact panel-major [panels, fours, 4] FP32 input buffer."""
    spec = Q8_SHAPES[shape_name]
    panels = spec["panels"]
    fours = spec["fours"]
    lane_fn = _q8_2panel_lane if panels == 2 else _q8_8panel_lane
    buf = bytearray(panels * fours * 16)
    for i in range(fours):
        lanes = [lane_fn(i, c) for c in range(4)]
        for k in range(panels):
            F32X4.pack_into(buf, (k * fours + i) * 16, lanes[0][k], lanes[1][k], lanes[2][k], lanes[3][k])
    return bytes(buf)


def q8_add_reference(part: bytes, fours: int, panels: int) -> bytes:
    """Independent CPU oracle for the panel sum: exact left-to-right FP32 sum."""
    if fours <= 0 or panels not in (2, 8):
        raise ValueError("invalid fours or panels")
    panel_bytes = fours * 16
    if len(part) != panels * panel_bytes:
        raise ValueError("part length mismatch")
    out = bytearray(panel_bytes)
    for i in range(fours):
        sx, sy, sz, sw = F32X4.unpack_from(part, i * 16)
        for k in range(1, panels):
            vx, vy, vz, vw = F32X4.unpack_from(part, (k * fours + i) * 16)
            sx = f32_add_rn(sx, vx)
            sy = f32_add_rn(sy, vy)
            sz = f32_add_rn(sz, vz)
            sw = f32_add_rn(sw, vw)
        F32X4.pack_into(out, i * 16, sx, sy, sz, sw)
    return bytes(out)


def q8_slice_panels_by_vectors(part: bytes, fours_global: int, panels: int, start: int, count: int) -> bytes:
    """Repack [panels, fours_global, 4] -> compact [panels, count, 4] for output vectors [start, start+count)."""
    if start < 0 or count <= 0 or start + count > fours_global:
        raise ValueError("invalid vector partition slice")
    if len(part) != panels * fours_global * 16:
        raise ValueError("global part size mismatch")
    chunks: List[bytes] = []
    for k in range(panels):
        off = (k * fours_global + start) * 16
        chunks.append(part[off : off + count * 16])
    return b"".join(chunks)


def guard_pattern(size: int, seed: int) -> bytes:
    return bytes(((i * 73 + seed * 37 + 0xA5) & 0xFF) for i in range(size))


@dataclasses.dataclass
class GuardedRunResult:
    output: bytes
    pre_guard_intact: bool
    post_guard_intact: bool
    oob_reads: int


def q8_exec_guarded(
    part: bytes,
    fours: int,
    panels: int,
    *,
    grid_x: Optional[int] = None,
    block_x: int = 256,
    panel_stride_f4: Optional[int] = None,
    panel_stride_bytes: Optional[int] = None,
    bound_mode: str = "exact",
    transpose_bid_tid: str = "none",
    aos_layout: bool = False,
    order_mode: str = "forward",
    init_plus_zero: bool = False,
    split_point: Optional[int] = None,
    swap_adj_k: Optional[int] = None,
    drop_panel: Optional[int] = None,
    rounding: str = "RN",
    post_guard_f4: int = 256,
) -> GuardedRunResult:
    """Guarded execution model of the panel sum supporting controlled mutants."""
    if grid_x is None:
        grid_x = (fours + block_x - 1) // block_x
    if panel_stride_bytes is None:
        stride_f4 = fours if panel_stride_f4 is None else panel_stride_f4
        panel_stride_bytes = stride_f4 * 16

    pre_bytes = 256
    out_bytes = fours * 16
    post_bytes = post_guard_f4 * 16
    pre_canary = guard_pattern(pre_bytes, 1)
    post_canary = guard_pattern(post_bytes, 2)
    # Fill output slot with non-zero poison so unwritten tail vectors are caught
    out_buf = bytearray(pre_canary + guard_pattern(out_bytes, 3) + post_canary)
    oob_reads = 0

    def read_f4(byte_off: int) -> Tuple[float, float, float, float]:
        nonlocal oob_reads
        if byte_off < 0 or byte_off + 16 > len(part):
            oob_reads += 1
            return (0.0, 0.0, 0.0, 0.0)
        return F32X4.unpack_from(part, byte_off)

    def write_f4(vec_idx: int, vals: Tuple[float, float, float, float]) -> None:
        byte_off = pre_bytes + vec_idx * 16
        if 0 <= byte_off and byte_off + 16 <= len(out_buf):
            F32X4.pack_into(out_buf, byte_off, *vals)

    def add_f(a: float, b: float) -> float:
        if rounding == "RN":
            return f32_add_rn(a, b)
        return f32_add_directed(a, b, rounding)

    def reduce_lane(vals: List[float]) -> float:
        if drop_panel is not None:
            vals = [v for k, v in enumerate(vals) if k != drop_panel]
        if swap_adj_k is not None:
            vals = list(vals)
            vals[swap_adj_k], vals[swap_adj_k + 1] = vals[swap_adj_k + 1], vals[swap_adj_k]
        if order_mode == "fp64":
            acc64 = 0.0 if init_plus_zero else vals[0]
            start = 0 if init_plus_zero else 1
            for v in vals[start:]:
                acc64 += v
            return f32_round(acc64)
        if order_mode == "reverse":
            seq = list(reversed(vals))
            acc = 0.0 if init_plus_zero else seq[0]
            for v in (seq if init_plus_zero else seq[1:]):
                acc = add_f(acc, v)
            return acc
        if order_mode == "pairwise":
            cur = list(vals)
            while len(cur) > 1:
                nxt = []
                for j in range(0, len(cur), 2):
                    if j + 1 < len(cur):
                        nxt.append(add_f(cur[j], cur[j + 1]))
                    else:
                        nxt.append(cur[j])
                cur = nxt
            return cur[0]
        if order_mode == "even_odd":
            ev = vals[0::2]
            od = vals[1::2]
            ae = ev[0]
            for v in ev[1:]:
                ae = add_f(ae, v)
            ao = od[0]
            for v in od[1:]:
                ao = add_f(ao, v)
            return add_f(ae, ao)
        if order_mode == "split":
            assert split_point is not None and 0 < split_point < len(vals)
            al = vals[0]
            for v in vals[1:split_point]:
                al = add_f(al, v)
            ar = vals[split_point]
            for v in vals[split_point + 1 :]:
                ar = add_f(ar, v)
            return add_f(al, ar)
        # Standard left-to-right forward order
        acc = 0.0 if init_plus_zero else vals[0]
        for v in (vals if init_plus_zero else vals[1:]):
            acc = add_f(acc, v)
        return acc

    for bid in range(grid_x):
        for tid in range(block_x):
            if transpose_bid_tid == "swap_bid_tid_mul_block":
                # Literally swapped blockIdx.x and threadIdx.x in `bid * blockDim.x + tid`
                i = tid * block_x + bid
            elif transpose_bid_tid == "rw_mismatch":
                # Loads from bid*blockDim+tid, stores to tid*gridDim+bid
                i = bid * block_x + tid
            else:
                i = bid * block_x + tid
            if bound_mode == "exact":
                if i >= fours:
                    continue
            elif bound_mode == "off_by_one_short":
                if i >= fours - 1:
                    continue
            elif bound_mode == "off_by_one_over":
                if i > fours:
                    continue
            elif bound_mode == "none":
                pass
            elif bound_mode == "tid_lt_77_all_blocks":
                if tid >= 77 or i >= fours:
                    continue
            elif bound_mode == "m256_drop_four_rows":
                if i >= 832:
                    continue
            else:
                raise ValueError(f"unknown bound_mode: {bound_mode}")

            if aos_layout:
                pvals = [read_f4((i * panels + k) * 16) for k in range(panels)]
            else:
                pvals = [read_f4(k * panel_stride_bytes + i * 16) for k in range(panels)]
            res = tuple(reduce_lane([pvals[k][c] for k in range(panels)]) for c in range(4))
            out_i = (tid * grid_x + bid) if transpose_bid_tid == "rw_mismatch" else i
            if bound_mode == "exact" and out_i >= fours:
                continue
            write_f4(out_i, res)

    return GuardedRunResult(
        output=bytes(out_buf[pre_bytes : pre_bytes + out_bytes]),
        pre_guard_intact=(bytes(out_buf[:pre_bytes]) == pre_canary),
        post_guard_intact=(bytes(out_buf[pre_bytes + out_bytes :]) == post_canary),
        oob_reads=oob_reads,
    )


# =============================================================================
# DOMAIN C: TWO-DEVICE PARTITION, REASSEMBLY & FAKE-DRIVER LIFECYCLE
# =============================================================================

POINTWISE_ENTRIES = ("dequant", "offset", "unsigned_weight", "unsigned_offset")


def make_pointwise_inputs(n: int = 513) -> Tuple[bytes, float, bytes]:
    """Independent reproduction of validation/pointwise.py recipe for length n."""
    q = bytes(i % 256 for i in range(n))
    x = b"".join(F32.pack(((i * 17) % 73 - 36) / 4.0) for i in range(n))
    return q, 0.5, x


def pointwise_reference(entry: str, q: bytes, scale: float, x: bytes) -> bytes:
    if entry not in POINTWISE_ENTRIES or not (1 <= len(q) <= 1024) or len(x) != 4 * len(q):
        raise ValueError("invalid pointwise arguments")
    signed = entry in ("dequant", "offset")
    mul = entry in ("dequant", "unsigned_weight")
    s = f32_round(scale)
    out = bytearray(len(x))
    for i, (xv,) in enumerate(F32.iter_unpack(x)):
        w = q[i] - 256 if (signed and q[i] >= 128) else q[i]
        prod = f32_round(w * s)
        res = f32_round(prod * xv) if mul else f32_round(prod + xv)
        F32.pack_into(out, 4 * i, res)
    return bytes(out)


class FakeDriverError(RuntimeError):
    pass


class CrossDeviceAliasingError(FakeDriverError):
    pass


class GuardCorruptionError(FakeDriverError):
    pass


@dataclasses.dataclass
class FakeAlloc:
    handle: int
    device: int
    ctx: int
    size: int
    pre_guard: bytes
    data: bytearray
    post_guard: bytes
    freed: bool = False


class FakeDualDriver:
    """Two-device isolated fake driver verifying ownership, guards, and teardown."""

    def __init__(self, fault_map: Optional[Dict[Tuple[int, str], str]] = None) -> None:
        self.fault_map: Dict[Tuple[int, str], str] = dict(fault_map or {})
        self.next_ctx = 100
        self.next_ptr = 0x10000
        self.contexts: Dict[int, Dict[str, object]] = {}
        self.allocs: Dict[int, FakeAlloc] = {}
        self.events: List[Tuple[int, str]] = []

    def _maybe_fault(self, device: int, op: str) -> None:
        self.events.append((device, op))
        msg = self.fault_map.get((device, op))
        if msg is not None:
            raise FakeDriverError(f"dev{device}:{op}:{msg}")

    def ctx_create(self, device: int) -> int:
        if device not in (0, 1):
            raise FakeDriverError(f"invalid device ordinal: {device}")
        self._maybe_fault(device, "ctx_create")
        ctx = self.next_ctx
        self.next_ctx += 1
        self.contexts[ctx] = {"device": device, "destroyed": False}
        return ctx

    def _check_ctx(self, device: int, ctx: int, op: str) -> None:
        info = self.contexts.get(ctx)
        if info is None or info["destroyed"]:
            raise FakeDriverError(f"dev{device}:{op}:invalid_or_destroyed_ctx:{ctx}")
        if info["device"] != device:
            raise CrossDeviceAliasingError(
                f"dev{device}:{op}:ctx {ctx} owned by dev{info['device']}"
            )

    def _check_alloc(self, device: int, ctx: int, handle: int, op: str) -> FakeAlloc:
        self._check_ctx(device, ctx, op)
        alloc = self.allocs.get(handle)
        if alloc is None:
            raise FakeDriverError(f"dev{device}:{op}:unknown_handle:{handle}")
        if alloc.freed:
            raise FakeDriverError(f"dev{device}:{op}:use_or_double_free:{handle}")
        if alloc.device != device or alloc.ctx != ctx:
            raise CrossDeviceAliasingError(
                f"dev{device}:{op}:handle {handle} owned by (dev{alloc.device}, ctx={alloc.ctx})"
            )
        return alloc

    def alloc(self, device: int, ctx: int, size: int, tag: str) -> int:
        self._check_ctx(device, ctx, f"alloc_{tag}")
        self._maybe_fault(device, f"alloc_{tag}")
        if size <= 0:
            raise FakeDriverError(f"dev{device}:alloc_{tag}:non_positive_size")
        handle = self.next_ptr
        self.next_ptr += 0x10000
        pre = guard_pattern(64, handle & 0xFF)
        post = guard_pattern(64, (handle >> 8) & 0xFF)
        self.allocs[handle] = FakeAlloc(
            handle=handle,
            device=device,
            ctx=ctx,
            size=size,
            pre_guard=pre,
            data=bytearray(guard_pattern(size, 0x5A)),
            post_guard=post,
        )
        return handle

    def htod(self, device: int, ctx: int, handle: int, payload: bytes) -> None:
        alloc = self._check_alloc(device, ctx, handle, "htod")
        self._maybe_fault(device, "htod")
        if len(payload) != alloc.size:
            raise FakeDriverError(f"dev{device}:htod:size_mismatch:{len(payload)}!={alloc.size}")
        alloc.data[:] = payload

    def launch_and_exec(
        self,
        device: int,
        ctx: int,
        in_handles: Sequence[int],
        out_handle: int,
        kernel_fn: Callable[[List[bytes]], bytes],
    ) -> None:
        in_allocs = [self._check_alloc(device, ctx, h, "launch") for h in in_handles]
        out_alloc = self._check_alloc(device, ctx, out_handle, "launch")
        if out_handle in in_handles:
            raise CrossDeviceAliasingError(f"dev{device}:launch:in_out_aliasing")
        self._maybe_fault(device, "launch")
        result = kernel_fn([bytes(a.data) for a in in_allocs])
        if len(result) > out_alloc.size:
            # Overflow corrupts post_guard explicitly
            out_alloc.data[:] = result[: out_alloc.size]
            out_alloc.post_guard = b"\xFF" * len(out_alloc.post_guard)
        elif len(result) < out_alloc.size:
            out_alloc.data[: len(result)] = result
        else:
            out_alloc.data[:] = result

    def sync(self, device: int, ctx: int) -> None:
        self._check_ctx(device, ctx, "sync")
        self._maybe_fault(device, "sync")

    def check_guards(self, device: int, ctx: int, handle: int) -> None:
        alloc = self._check_alloc(device, ctx, handle, "guard_check")
        self._maybe_fault(device, "guard_check")
        exp_pre = guard_pattern(64, alloc.handle & 0xFF)
        exp_post = guard_pattern(64, (alloc.handle >> 8) & 0xFF)
        if alloc.pre_guard != exp_pre or alloc.post_guard != exp_post:
            raise GuardCorruptionError(f"dev{device}:guard_check:canary_corrupted")

    def dtoh(self, device: int, ctx: int, handle: int) -> bytes:
        alloc = self._check_alloc(device, ctx, handle, "dtoh")
        self._maybe_fault(device, "dtoh")
        return bytes(alloc.data)

    def free(self, device: int, ctx: int, handle: int, tag: str) -> None:
        alloc = self._check_alloc(device, ctx, handle, f"free_{tag}")
        alloc.freed = True
        self._maybe_fault(device, f"free_{tag}")

    def ctx_destroy(self, device: int, ctx: int) -> None:
        self._check_ctx(device, ctx, "ctx_destroy")
        self.contexts[ctx]["destroyed"] = True
        self._maybe_fault(device, "ctx_destroy")

    def audit_clean(self) -> List[str]:
        issues: List[str] = []
        for h, a in self.allocs.items():
            if not a.freed:
                issues.append(f"leaked_alloc:dev{a.device}:handle={h}")
        for ctx, info in self.contexts.items():
            if not info["destroyed"]:
                issues.append(f"leaked_ctx:dev{info['device']}:ctx={ctx}")
        return issues


@dataclasses.dataclass
class DualOutcome:
    ok: bool
    output: Optional[bytes]
    primary_error: Optional[str]
    cleanup_errors: List[str]
    audit_issues: List[str]


def run_dual_session(
    driver: FakeDualDriver,
    devices: Tuple[int, int],
    slices: Tuple[Tuple[List[bytes], int, Callable[[List[bytes]], bytes]], Tuple[List[bytes], int, Callable[[List[bytes]], bytes]]],
    *,
    allow_same_device: bool = False,
    share_ctx: bool = False,
    alias_dev0_ptr_to_dev1: bool = False,
    publish_partial_on_fail: bool = False,
    publish_on_teardown_fail: bool = False,
    skip_dev0_cleanup_on_dev1_fail: bool = False,
    swap_reassembly: bool = False,
    duplicate_dev0_output: bool = False,
) -> DualOutcome:
    """Reference two-device independent session runner (with optional mutant flags)."""
    d0, d1 = devices
    if not allow_same_device and d0 == d1:
        return DualOutcome(False, None, f"aliasing:same_device_ordinal:{d0}", [], [])

    primary_error: Optional[str] = None
    cleanup_errors: List[str] = []
    # Track per-device owned state independently
    state = [
        {"dev": d0, "ctx": None, "in_h": [], "out_h": None, "out_bytes": None},
        {"dev": d1, "ctx": None, "in_h": [], "out_h": None, "out_bytes": None},
    ]

    try:
        # Phase 1: create independent contexts & allocate + upload + launch + sync + guard + dtoh
        for idx in (0, 1):
            st = state[idx]
            dev = st["dev"]
            in_bufs, out_len, kfn = slices[idx]
            if share_ctx and idx == 1:
                st["ctx"] = state[0]["ctx"]
            else:
                st["ctx"] = driver.ctx_create(dev)
            ctx = st["ctx"]
            for j, buf in enumerate(in_bufs):
                if alias_dev0_ptr_to_dev1 and idx == 1 and j == 0:
                    h = state[0]["in_h"][0]
                else:
                    h = driver.alloc(dev, ctx, len(buf), f"in{j}")
                    st["in_h"].append(h)
                driver.htod(dev, ctx, h, buf)
            out_h = driver.alloc(dev, ctx, out_len, "out")
            st["out_h"] = out_h
            exec_in_handles = (
                [state[0]["in_h"][0]] + st["in_h"] if (alias_dev0_ptr_to_dev1 and idx == 1) else list(st["in_h"])
            )
            driver.launch_and_exec(dev, ctx, exec_in_handles, out_h, kfn)
            driver.sync(dev, ctx)
            driver.check_guards(dev, ctx, out_h)
            st["out_bytes"] = driver.dtoh(dev, ctx, out_h)
    except Exception as exc:
        primary_error = str(exc)

    # Phase 2: unwind ONLY owned resources, once, in LIFO order, recording cleanup errors
    for idx in (1, 0):
        if skip_dev0_cleanup_on_dev1_fail and idx == 0 and primary_error is not None:
            continue
        st = state[idx]
        dev = st["dev"]
        ctx = st["ctx"]
        if ctx is None:
            continue
        if share_ctx and idx == 1:
            # Shared ctx is invalid; still try freeing owned allocs under dev1
            pass
        if st["out_h"] is not None:
            try:
                driver.free(dev, ctx, st["out_h"], "out")
            except Exception as exc:
                cleanup_errors.append(str(exc))
            st["out_h"] = None
        for j in range(len(st["in_h"]) - 1, -1, -1):
            h = st["in_h"][j]
            try:
                driver.free(dev, ctx, h, f"in{j}")
            except Exception as exc:
                cleanup_errors.append(str(exc))
        st["in_h"].clear()
        if not (share_ctx and idx == 1):
            try:
                driver.ctx_destroy(dev, ctx)
            except Exception as exc:
                cleanup_errors.append(str(exc))
        st["ctx"] = None

    audit_issues = driver.audit_clean()

    if primary_error is not None:
        if publish_partial_on_fail and state[0]["out_bytes"] is not None:
            partial = state[0]["out_bytes"] + bytes(slices[1][1])
            return DualOutcome(False, partial, primary_error, cleanup_errors, audit_issues)
        return DualOutcome(False, None, primary_error, cleanup_errors, audit_issues)

    if cleanup_errors or audit_issues:
        first = cleanup_errors[0] if cleanup_errors else audit_issues[0]
        extra = cleanup_errors[1:] if cleanup_errors else []
        if publish_on_teardown_fail and state[0]["out_bytes"] is not None and state[1]["out_bytes"] is not None:
            combined = state[0]["out_bytes"] + state[1]["out_bytes"]
            return DualOutcome(False, combined, first, extra, audit_issues)
        return DualOutcome(False, None, first, extra, audit_issues)

    b0 = state[0]["out_bytes"]
    b1 = state[1]["out_bytes"]
    assert b0 is not None and b1 is not None
    if duplicate_dev0_output:
        combined = b0 + b0[: len(b1)]
    elif swap_reassembly:
        combined = b1 + b0
    else:
        combined = b0 + b1
    return DualOutcome(True, combined, None, [], audit_issues)


def validate_swap_partition(total_lanes: int, split_lanes: Tuple[int, int]) -> None:
    a, b = split_lanes
    if a <= 0 or b <= 0 or a + b != total_lanes:
        raise ValueError(f"invalid swap partition {split_lanes} for {total_lanes} lanes")
    if (a % SWAP_BLOCK_LANES) != 0 or (b % SWAP_BLOCK_LANES) != 0:
        raise ValueError(f"swap partition {split_lanes} splits a 64-lane block")


def validate_q8_partition(
    fours: int,
    panels: int,
    axis: str,
    split: Tuple[int, int],
) -> None:
    if axis != "output_vectors":
        raise ValueError(
            f"forbidden Q8 partition axis {axis!r}: never split an ordered FP32 sum across devices"
        )
    a, b = split
    if a <= 0 or b <= 0 or a + b != fours:
        raise ValueError(f"invalid Q8 output-vector partition {split} for fours={fours}")


# =============================================================================
# MANIFEST GENERATION & FROZEN EXPECTED DIGESTS
# =============================================================================

# Frozen expected output hashes (measured in isolated bwrap; never mutated by candidates)
FROZEN_EXPECTED_HASHES: Dict[str, str] = {
    "pointwise_dequant_512": "42a289c5a703bed97b301cbc3eee6644d3409ebeca252b4c88cdcdaf12559392",
    "pointwise_dequant_513": "ccc0a3f6afad34f1b8235f1a9cd28e04ba84eccd6966dd66ceacbac4a48484fc",
    "pointwise_offset_512": "13ec4cbdff74b8aa6816aeaefbb4f3738bf2fcdaa3c9a87b0dd654bd44a2e7ef",
    "pointwise_offset_513": "e533cb78d07492f953d735563d956c136e60669f9967994a90129b7d171eae69",
    "pointwise_unsigned_offset_512": "e8cb585a5d725bbce6c58424ec730aa0c419ea9cd3e87ab49d034d2a322e0e62",
    "pointwise_unsigned_offset_513": "d3f04022ad5cb08a23dcaab8978d2c4e7648ac13d4dd0ae82860c10b80566620",
    "pointwise_unsigned_weight_512": "fcf7fe14c4f8ed44586c46a90b497d11bfe851b1674ab80d6cc69c9a93e7f7b9",
    "pointwise_unsigned_weight_513": "0233b1e6680b24a01f7bca20e06d3ce253d4ad9a9cdd3da51b027e30b41070e4",
    "q8_2panel": "8660e5be8adeab907e99c57b16a1278204b21fa612fecf2395746ced844a61d4",
    "q8_8panel": "839287252929ad09c5e6b9a09f5015df9517a81e9f754f57e7c56ee373eb36eb",
    "swap_1blk_64": "ce3f1304d3287f12f234e64642feb983e26a65e73d27b6557d989f2d6564fc8b",
    "swap_2blk_128": "f156d1b574ff98c9633b8d89fa5854d7daa80de6b7a0288ed3acb7927431b458",
    "swap_3blk_192": "8693ec7f7d6a09b6c93eaee6a2d2c84292ba9613731c0c2421fad8e523c81385",
}


def build_challenge_cases() -> Dict[str, dict]:
    """Generate all challenge cases and compute exact input/slice/output hashes."""
    cases: Dict[str, dict] = {}

    # 1. Swap cases (1, 2, 3 blocks)
    for num_blocks in (1, 2, 3):
        name = f"swap_{num_blocks}blk_{num_blocks * 64}"
        inp = make_swap_input(num_blocks)
        exp = swap_reference_algebraic(inp, num_blocks)
        # Verify warp-scheduled machine agrees across ALL valid schedules
        for sched in ("warp0_first", "warp1_first", "staggered_interleave"):
            got, viols = swap_warp_machine(inp, num_blocks, 64, has_barrier=True, schedule=sched)
            assert not viols and got == exp, f"{name} schedule {sched} mismatch"
        entry = {
            "domain": "swap",
            "recipe": f"u32 SplitMix32(i+1) for i in 0..{num_blocks * 64 - 1}; out[i] = in[i ^ 33]",
            "num_blocks": num_blocks,
            "lanes": num_blocks * 64,
            "input_bytes": len(inp),
            "input_sha256": sha256_hex(inp),
            "output_bytes": len(exp),
            "output_sha256": sha256_hex(exp),
        }
        if num_blocks == 2:
            # Dual-die symmetric whole-block split: 1+1 blocks (64+64 lanes)
            s0, s1 = inp[:256], inp[256:]
            o0, o1 = swap_reference_algebraic(s0, 1), swap_reference_algebraic(s1, 1)
            assert o0 + o1 == exp
            entry["dual_splits"] = {
                "64_64": {
                    "dev0_in_sha256": sha256_hex(s0),
                    "dev1_in_sha256": sha256_hex(s1),
                    "dev0_out_sha256": sha256_hex(o0),
                    "dev1_out_sha256": sha256_hex(o1),
                    "joined_sha256": sha256_hex(o0 + o1),
                }
            }
        elif num_blocks == 3:
            # Dual-die asymmetric whole-block split: 2+1 blocks (128+64 lanes)
            s0, s1 = inp[:512], inp[512:]
            o0, o1 = swap_reference_algebraic(s0, 2), swap_reference_algebraic(s1, 1)
            assert o0 + o1 == exp
            entry["dual_splits"] = {
                "128_64": {
                    "dev0_in_sha256": sha256_hex(s0),
                    "dev1_in_sha256": sha256_hex(s1),
                    "dev0_out_sha256": sha256_hex(o0),
                    "dev1_out_sha256": sha256_hex(o1),
                    "joined_sha256": sha256_hex(o0 + o1),
                }
            }
        cases[name] = entry

    # 2. Q8 ordered panel sum cases (2-panel and 8-panel)
    q8_splits = {
        "q8_2panel": [("3328_3328", (3328, 3328)), ("3405_3251", (3405, 3251))],
        "q8_8panel": [("512_333", (512, 333)), ("423_422", (423, 422))],
    }
    for name, spec in Q8_SHAPES.items():
        panels, fours, blocks, tail = q8_geometry(spec["m"], spec["n"], spec["k"])
        assert (panels, fours, blocks, tail) == (spec["panels"], spec["fours"], spec["blocks"], spec["tail"])
        part = make_q8_panels_input(name)
        exp = q8_add_reference(part, fours, panels)
        # Verify guarded execution agrees and leaves both guards untouched
        gr = q8_exec_guarded(part, fours, panels)
        assert gr.output == exp and gr.pre_guard_intact and gr.post_guard_intact and gr.oob_reads == 0
        # Verify every float4 output vector is globally unique (maximizes permutation sensitivity)
        uniq_vecs = {exp[i * 16 : (i + 1) * 16] for i in range(fours)}
        assert len(uniq_vecs) == fours, f"{name}: duplicate float4 output vector ({len(uniq_vecs)}/{fours})"

        dual_info = {}
        for split_label, (f0, f1) in q8_splits[name]:
            validate_q8_partition(fours, panels, "output_vectors", (f0, f1))
            p0 = q8_slice_panels_by_vectors(part, fours, panels, 0, f0)
            p1 = q8_slice_panels_by_vectors(part, fours, panels, f0, f1)
            o0 = q8_add_reference(p0, f0, panels)
            o1 = q8_add_reference(p1, f1, panels)
            assert o0 + o1 == exp
            dual_info[split_label] = {
                "fours_split": [f0, f1],
                "dev0_part_bytes": len(p0),
                "dev1_part_bytes": len(p1),
                "dev0_part_sha256": sha256_hex(p0),
                "dev1_part_sha256": sha256_hex(p1),
                "dev0_out_sha256": sha256_hex(o0),
                "dev1_out_sha256": sha256_hex(o1),
                "joined_sha256": sha256_hex(o0 + o1),
            }

        cases[name] = {
            "domain": "q8_panels",
            "shape": [spec["m"], spec["n"], spec["k"]],
            "panels": panels,
            "fours": fours,
            "blocks": blocks,
            "tail_active_vectors": tail,
            "input_bytes": len(part),
            "input_sha256": sha256_hex(part),
            "output_bytes": len(exp),
            "output_sha256": sha256_hex(exp),
            "unique_float4_outputs": len(uniq_vecs),
            "dual_splits": dual_info,
        }

    # 3. Pointwise dual-die cases (4 entries, 513 asymmetric 257+256 & 512 symmetric 256+256)
    for n_lanes, split in ((513, (257, 256)), (512, (256, 256))):
        q, scale, x = make_pointwise_inputs(n_lanes)
        s0, s1 = split
        for op in POINTWISE_ENTRIES:
            name = f"pointwise_{op}_{n_lanes}"
            full = pointwise_reference(op, q, scale, x)
            o0 = pointwise_reference(op, q[:s0], scale, x[: 4 * s0])
            o1 = pointwise_reference(op, q[s0:], scale, x[4 * s0 :])
            assert o0 + o1 == full
            cases[name] = {
                "domain": "dual_pointwise",
                "entry": op,
                "lanes": n_lanes,
                "split": [s0, s1],
                "q_sha256": sha256_hex(q),
                "x_sha256": sha256_hex(x),
                "output_bytes": len(full),
                "output_sha256": sha256_hex(full),
                "dev0_out_sha256": sha256_hex(o0),
                "dev1_out_sha256": sha256_hex(o1),
            }

    return cases


# =============================================================================
# CONCRETE MUTANT SENSITIVITY SUITE
# =============================================================================

@dataclasses.dataclass
class MutantResult:
    name: str
    category: str
    caught: bool
    detail: str


def run_mutant_sensitivity(swap_cubin_path: pathlib.Path) -> Tuple[List[MutantResult], MutantResult]:
    """Run all concrete wrong implementations and prove detection sensitivity.

    Returns (mutants, calibrated_blind_spot_control).
    """
    results: List[MutantResult] = []

    # --- A. 64-lane swap execution mutants (on 2-block 128-lane fixture) ---
    inp2 = make_swap_input(2)
    exp2 = swap_reference_algebraic(inp2, 2)

    def check_swap_mutant(name: str, category: str, got: bytes, viols: List[str]) -> None:
        caught = (got != exp2) or bool(viols)
        diff = first_diff_u32(exp2, got)
        detail = f"{diff}" + (f"; violations={viols[:2]}" if viols else "")
        results.append(MutantResult(name, category, caught, detail))

    # 1. Warp-only shuffle (^ 1, or shfl.bfly with mask 33 wrapping mod 32)
    g, v = swap_warp_machine(inp2, 2, 64, shared_xor=0, shfl_mask=33)
    check_swap_mutant("swap_warp_only_xor1_or_mask33", "wrong_warp_vs_block", g, v)

    # 2. Shared cross-warp only (^ 32, omits shfl.bfly 1)
    g, v = swap_warp_machine(inp2, 2, 64, shared_xor=32, shfl_mask=0)
    check_swap_mutant("swap_shared_only_xor32", "wrong_warp_vs_block", g, v)

    # 3. Wrong shfl laneMask = 2 (^ 34)
    g, v = swap_warp_machine(inp2, 2, 64, shared_xor=32, shfl_mask=2)
    check_swap_mutant("swap_wrong_shfl_mask2", "wrong_warp_vs_block", g, v)

    # 4. Transposed block vs warp ordering (i = 32*b + 64*w + lane -> swaps across blocks)
    g, v = swap_warp_machine(inp2, 2, 64, transpose_block_warp=True)
    check_swap_mutant("swap_transpose_block_warp", "wrong_warp_vs_block", g, v)

    # 5. Wrong ctaid shift (b << 5 instead of b << 6 -> overlapping blocks)
    g, v = swap_warp_machine(inp2, 2, 64, block_shift=5)
    check_swap_mutant("swap_block_stride_32_shl5", "wrong_warp_vs_block", g, v)

    # 6. Wrong launch width: 4 blocks x 32 threads instead of 2 blocks x 64 threads
    g, v = swap_warp_machine(inp2, 4, 32)
    check_swap_mutant("swap_launch_4x32", "wrong_warp_vs_block", g, v)

    # 7. Wrong launch width: 1 block x 128 threads instead of 2 blocks x 64 threads
    g, v = swap_warp_machine(inp2, 1, 128)
    check_swap_mutant("swap_launch_1x128", "wrong_warp_vs_block", g, v)

    # 8. Shared tile global across blocks instead of block-private
    g, v = swap_warp_machine(inp2, 2, 64, private_shared=False)
    check_swap_mutant("swap_global_shared_tile_bleed", "wrong_warp_vs_block", g, v)

    # 9-11. Missing BAR.SYNC 0 under adversarial warp schedules
    g, v = swap_warp_machine(inp2, 2, 64, has_barrier=False, schedule="warp0_first")
    check_swap_mutant("swap_missing_barrier_warp0_first", "missing_barrier", g, v)

    g, v = swap_warp_machine(inp2, 2, 64, has_barrier=False, schedule="warp1_first")
    check_swap_mutant("swap_missing_barrier_warp1_first", "missing_barrier", g, v)

    g, v = swap_warp_machine(inp2, 2, 64, has_barrier=False, schedule="staggered_interleave")
    check_swap_mutant("swap_missing_barrier_staggered", "missing_barrier", g, v)

    g, v = swap_warp_machine(inp2, 2, 64, has_barrier=False, schedule="warp0_first", reuse_stale_shared=True)
    # Verify block 1 specifically read block 0's stale tile (not 0xDEAD poison) and still mismatches!
    b1_got = g[256:]
    b1_exp = exp2[256:]
    b1_first, = U32.unpack_from(b1_got, 0)
    assert (b1_first & 0xFFFF0000) != 0xDEAD0000 and b1_got != b1_exp
    results.append(MutantResult(
        "swap_missing_barrier_stale_cta_reuse",
        "missing_barrier",
        (b1_got != b1_exp),
        f"block 1 leaked block 0 tile: {first_diff_u32(b1_exp, b1_got)}",
    ))

    # Calibrated blind-spot control: naive lockstep simulator hides missing barrier!
    g_lock, v_lock = swap_warp_machine(inp2, 2, 64, has_barrier=False, schedule="lockstep_naive")
    blind_spot_control = MutantResult(
        name="control_missing_barrier_naive_lockstep",
        category="calibrated_blind_spot",
        caught=(g_lock != exp2) or bool(v_lock),
        detail="EXPECTED UNCAUGHT under naive lockstep (proves adversarial warp schedule + ELF check are required)",
    )

    # --- A2. Static swap.cubin ELF/SASS structural mutants ---
    ref_cubin = swap_cubin_path.read_bytes()
    assert sha256_hex(ref_cubin) == SWAP_CUBIN_EXPECTED_SHA256
    assert inspect_swap_cubin(ref_cubin) == [], "reference swap.cubin failed structural check"

    def mutate_cubin(name: str, category: str, patch_fn: Callable[[bytearray], None]) -> None:
        buf = bytearray(ref_cubin)
        patch_fn(buf)
        errs = inspect_swap_cubin(bytes(buf))
        results.append(MutantResult(name, category, bool(errs), "; ".join(errs[:2])))

    # NOP BAR.SYNC 0x0 at .text.swap (0x4c0) + 0x88
    mutate_cubin(
        "cubin_nop_barsync",
        "missing_barrier",
        lambda b: U64.pack_into(b, 0x4C0 + 0x88, 0x85800000001C3C02),
    )
    # Clear SHF_BARRIERS bit (0x100000) in section header [8] (.text.swap) sh_flags (+8)
    e_shoff, = U64.unpack_from(ref_cubin, 40)
    sh_text = e_shoff + 8 * 64
    sh_shared = e_shoff + 9 * 64
    sh_const = e_shoff + 7 * 64
    mutate_cubin(
        "cubin_clear_shf_barriers",
        "missing_barrier",
        lambda b: U64.pack_into(b, sh_text + 8, 0x0000000000000006),
    )
    # Shrink .nv.shared.swap sh_size (+32) from 256 to 128
    mutate_cubin(
        "cubin_shrink_shared_128",
        "wrong_shared_alloc",
        lambda b: U64.pack_into(b, sh_shared + 32, 128),
    )
    # Zero .nv.shared.swap sh_size
    mutate_cubin(
        "cubin_zero_shared_alloc",
        "wrong_shared_alloc",
        lambda b: U64.pack_into(b, sh_shared + 32, 0),
    )
    # Corrupt Control Word 2 at .text.swap + 0x80
    mutate_cubin(
        "cubin_corrupt_control_word2",
        "wrong_control_word",
        lambda b: U64.pack_into(b, 0x4C0 + 0x80, 0x080000BC10DCDCB9),
    )
    # Wrong register count 9 instead of 12 in .text.swap sh_info (+44)
    mutate_cubin(
        "cubin_wrong_regcount_9",
        "wrong_abi_metadata",
        lambda b: U32.pack_into(b, sh_text + 44, 0x09000005),
    )
    # Pointwise ABI cbank size 0x160 instead of 0x150 on .nv.constant0.swap
    mutate_cubin(
        "cubin_wrong_cbank_param_size",
        "wrong_abi_metadata",
        lambda b: U64.pack_into(b, sh_const + 32, 0x160),
    )

    # --- B. Ordered FP32 Q8 panel sum mutants (2-panel and 8-panel) ---
    part8 = make_q8_panels_input("q8_8panel")
    exp8 = q8_add_reference(part8, 845, 8)
    part2 = make_q8_panels_input("q8_2panel")
    exp2p = q8_add_reference(part2, 6656, 2)

    def check_q8_mutant(name: str, category: str, exp: bytes, gr: GuardedRunResult) -> None:
        guard_fail = (not gr.pre_guard_intact) or (not gr.post_guard_intact) or (gr.oob_reads > 0)
        caught = (gr.output != exp) or guard_fail
        parts = []
        if gr.output != exp:
            parts.append(first_diff_f32(exp, gr.output))
        if not gr.pre_guard_intact:
            parts.append("pre_guard_smashed")
        if not gr.post_guard_intact:
            parts.append("post_guard_smashed")
        if gr.oob_reads:
            parts.append(f"oob_reads={gr.oob_reads}")
        results.append(MutantResult(name, category, caught, "; ".join(parts)))

    # 77-vector tail & bounds/guard mutants (8-panel)
    check_q8_mutant("q8_8p_drop_tail_block_768", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, grid_x=3))
    check_q8_mutant("q8_8p_tail_off_by_one_short_844", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, bound_mode="off_by_one_short"))
    check_q8_mutant("q8_8p_tail_off_by_one_over_846", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, bound_mode="off_by_one_over"))
    check_q8_mutant("q8_8p_missing_bounds_check_1024", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, bound_mode="none"))
    check_q8_mutant("q8_8p_tid_lt_77_all_blocks", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, bound_mode="tid_lt_77_all_blocks"))
    check_q8_mutant("q8_8p_drop_four_rows_m256_832", "77_vector_tail", exp8, q8_exec_guarded(part8, 845, 8, bound_mode="m256_drop_four_rows"))

    # Wrong block/thread ordering & single-device panel stride mutants
    check_q8_mutant("q8_8p_swap_bid_tid_mul_block", "wrong_warp_vs_block", exp8, q8_exec_guarded(part8, 845, 8, transpose_bid_tid="swap_bid_tid_mul_block"))
    check_q8_mutant("q8_8p_rw_transpose_bid_tid", "wrong_warp_vs_block", exp8, q8_exec_guarded(part8, 845, 8, transpose_bid_tid="rw_mismatch"))
    check_q8_mutant("q8_8p_padded_grid_stride_1024", "wrong_panel_stride", exp8, q8_exec_guarded(part8, 845, 8, panel_stride_f4=1024))
    check_q8_mutant("q8_8p_float_stride_not_float4", "wrong_panel_stride", exp8, q8_exec_guarded(part8, 845, 8, panel_stride_bytes=845 * 4))
    check_q8_mutant("q8_8p_aos_panel_minor_layout", "wrong_panel_stride", exp8, q8_exec_guarded(part8, 845, 8, aos_layout=True))
    check_q8_mutant("q8_2p_float_stride_not_float4", "wrong_panel_stride", exp2p, q8_exec_guarded(part2, 6656, 2, panel_stride_bytes=6656 * 4))
    check_q8_mutant("q8_2p_drop_panel1", "reassociation_or_order", exp2p, q8_exec_guarded(part2, 6656, 2, drop_panel=1))

    # Reassociation, rounding, and signed-zero mutants (also verified inside the 77-vector tail [768..844]!)
    tail_off = 768 * 16
    exp8_tail = exp8[tail_off:]

    def check_q8_8p_order_mutant(name: str, gr: GuardedRunResult) -> None:
        assert gr.output[tail_off:] != exp8_tail, f"{name}: did not trigger inside 77-vector tail!"
        check_q8_mutant(name, "reassociation", exp8, gr)

    check_q8_8p_order_mutant("q8_8p_fp64_accumulator", q8_exec_guarded(part8, 845, 8, order_mode="fp64"))
    check_q8_8p_order_mutant("q8_8p_reverse_order", q8_exec_guarded(part8, 845, 8, order_mode="reverse"))
    check_q8_8p_order_mutant("q8_8p_pairwise_tree", q8_exec_guarded(part8, 845, 8, order_mode="pairwise"))
    check_q8_8p_order_mutant("q8_8p_even_odd_unroll", q8_exec_guarded(part8, 845, 8, order_mode="even_odd"))
    for s in range(1, 7):
        check_q8_8p_order_mutant(f"q8_8p_split_panels_{s}_{8 - s}", q8_exec_guarded(part8, 845, 8, order_mode="split", split_point=s))
    for k in range(1, 7):
        check_q8_8p_order_mutant(f"q8_8p_swap_adj_panels_{k}_{k + 1}", q8_exec_guarded(part8, 845, 8, swap_adj_k=k))
    check_q8_8p_order_mutant("q8_8p_init_plus_zero", q8_exec_guarded(part8, 845, 8, init_plus_zero=True))
    check_q8_mutant("q8_2p_init_plus_zero", "reassociation", exp2p, q8_exec_guarded(part2, 6656, 2, init_plus_zero=True))
    check_q8_mutant("q8_2p_round_toward_zero", "reassociation", exp2p, q8_exec_guarded(part2, 6656, 2, rounding="RZ"))
    check_q8_mutant("q8_2p_round_up", "reassociation", exp2p, q8_exec_guarded(part2, 6656, 2, rounding="RU"))
    check_q8_8p_order_mutant("q8_8p_round_toward_zero", q8_exec_guarded(part8, 845, 8, rounding="RZ"))

    # --- C. Two-device partition, reassembly, global vs local stride, swapped dies & partial output mutants ---
    # C1. Pointwise dual-die swapped dies (513 asym 257+256 & 512 sym 256+256)
    for n_lanes, s0 in ((513, 257), (512, 256)):
        q, scale, x = make_pointwise_inputs(n_lanes)
        full_pw = pointwise_reference("dequant", q, scale, x)
        s1 = n_lanes - s0
        sl = (
            ([q[:s0], x[: 4 * s0]], 4 * s0, lambda bufs, sc=scale: pointwise_reference("dequant", bufs[0], sc, bufs[1])),
            ([q[s0:], x[4 * s0 :]], 4 * s1, lambda bufs, sc=scale: pointwise_reference("dequant", bufs[0], sc, bufs[1])),
        )
        # Positive control
        ok_res = run_dual_session(FakeDualDriver(), (0, 1), sl)
        assert ok_res.ok and ok_res.output == full_pw and not ok_res.audit_issues
        # Mutant: swapped dies
        bad = run_dual_session(FakeDualDriver(), (0, 1), sl, swap_reassembly=True)
        results.append(MutantResult(
            f"dual_swapped_dies_pointwise_{n_lanes}",
            "swapped_dies",
            bad.output != full_pw,
            first_diff_f32(full_pw, bad.output or b""),
        ))
        # Mutant: duplicate die 0 output
        bad_dup = run_dual_session(FakeDualDriver(), (0, 1), sl, duplicate_dev0_output=True)
        results.append(MutantResult(
            f"dual_duplicate_die0_pointwise_{n_lanes}",
            "swapped_dies",
            bad_dup.output != full_pw,
            first_diff_f32(full_pw, bad_dup.output or b""),
        ))

    # C2. Swap dual-die (symmetric 64+64 and asymmetric 128+64) + illegal mid-block splits
    for nblk, b0, b1 in ((2, 1, 1), (3, 2, 1)):
        inp_s = make_swap_input(nblk)
        exp_s = swap_reference_algebraic(inp_s, nblk)
        cut = b0 * 64 * 4
        sl_s = (
            ([inp_s[:cut]], cut, lambda bufs, nb=b0: swap_reference_algebraic(bufs[0], nb)),
            ([inp_s[cut:]], len(inp_s) - cut, lambda bufs, nb=b1: swap_reference_algebraic(bufs[0], nb)),
        )
        ok_s = run_dual_session(FakeDualDriver(), (0, 1), sl_s)
        assert ok_s.ok and ok_s.output == exp_s and not ok_s.audit_issues
        bad_s = run_dual_session(FakeDualDriver(), (0, 1), sl_s, swap_reassembly=True)
        results.append(MutantResult(
            f"dual_swapped_dies_swap_{b0}blk_{b1}blk",
            "swapped_dies",
            bad_s.output != exp_s,
            first_diff_u32(exp_s, bad_s.output or b""),
        ))

    for bad_split in ((32, 96), (63, 65), (96, 32), (0, 128)):
        try:
            validate_swap_partition(128, bad_split)
            caught = False
            msg = "unexpectedly accepted"
        except ValueError as exc:
            caught = True
            msg = str(exc)
        results.append(MutantResult(f"dual_swap_illegal_split_{bad_split[0]}_{bad_split[1]}", "wrong_warp_vs_block", caught, msg))

    # C3. Q8 dual-die: global vs local panel stride, flat split, forbidden panel split, swapped dies, tail on die 1
    p8_0 = q8_slice_panels_by_vectors(part8, 845, 8, 0, 512)
    p8_1 = q8_slice_panels_by_vectors(part8, 845, 8, 512, 333)
    sl_q8 = (
        ([p8_0], 512 * 16, lambda bufs: q8_add_reference(bufs[0], 512, 8)),
        ([p8_1], 333 * 16, lambda bufs: q8_add_reference(bufs[0], 333, 8)),
    )
    ok_q8 = run_dual_session(FakeDualDriver(), (0, 1), sl_q8)
    assert ok_q8.ok and ok_q8.output == exp8 and not ok_q8.audit_issues

    # Swapped dies on Q8 8-panel (512+333), Q8 8-panel unaligned (423+422), and Q8 2-panel symmetric (3328+3328)
    bad_q8_swap = run_dual_session(FakeDualDriver(), (0, 1), sl_q8, swap_reassembly=True)
    results.append(MutantResult("dual_swapped_dies_q8_8p_512_333", "swapped_dies", bad_q8_swap.output != exp8, first_diff_f32(exp8, bad_q8_swap.output or b"")))

    p8_423 = q8_slice_panels_by_vectors(part8, 845, 8, 0, 423)
    p8_422 = q8_slice_panels_by_vectors(part8, 845, 8, 423, 422)
    sl_q8_asym = (
        ([p8_423], 423 * 16, lambda bufs: q8_add_reference(bufs[0], 423, 8)),
        ([p8_422], 422 * 16, lambda bufs: q8_add_reference(bufs[0], 422, 8)),
    )
    ok_q8_asym = run_dual_session(FakeDualDriver(), (0, 1), sl_q8_asym)
    assert ok_q8_asym.ok and ok_q8_asym.output == exp8 and not ok_q8_asym.audit_issues
    bad_q8_asym_swap = run_dual_session(FakeDualDriver(), (0, 1), sl_q8_asym, swap_reassembly=True)
    results.append(MutantResult("dual_swapped_dies_q8_8p_423_422_unaligned", "swapped_dies", bad_q8_asym_swap.output != exp8, first_diff_f32(exp8, bad_q8_asym_swap.output or b"")))

    p2_0 = q8_slice_panels_by_vectors(part2, 6656, 2, 0, 3328)
    p2_1 = q8_slice_panels_by_vectors(part2, 6656, 2, 3328, 3328)
    sl_q2 = (
        ([p2_0], 3328 * 16, lambda bufs: q8_add_reference(bufs[0], 3328, 2)),
        ([p2_1], 3328 * 16, lambda bufs: q8_add_reference(bufs[0], 3328, 2)),
    )
    ok_q2 = run_dual_session(FakeDualDriver(), (0, 1), sl_q2)
    assert ok_q2.ok and ok_q2.output == exp2p
    bad_q2_swap = run_dual_session(FakeDualDriver(), (0, 1), sl_q2, swap_reassembly=True)
    results.append(MutantResult("dual_swapped_dies_q8_2p_3328_3328_sym", "swapped_dies", bad_q2_swap.output != exp2p, first_diff_f32(exp2p, bad_q2_swap.output or b"")))

    # Wrong global vs local panel stride mutant 1: local stride (512 / 333) applied to un-repacked global buffer (the panel sum trap!)
    g0_local_on_global = q8_exec_guarded(part8, 512, 8, panel_stride_f4=512).output
    g1_local_on_global = q8_exec_guarded(part8[512 * 16 :], 333, 8, panel_stride_f4=333).output
    comb1 = g0_local_on_global + g1_local_on_global
    results.append(MutantResult(
        "dual_q8_local_stride_on_global_buf",
        "wrong_global_vs_local_stride",
        comb1 != exp8,
        first_diff_f32(exp8, comb1),
    ))

    # Wrong global vs local panel stride mutant 2: global stride (845) applied to compact local buffers [8, 512, 4] & [8, 333, 4]
    r0_glob = q8_exec_guarded(p8_0, 512, 8, panel_stride_f4=845)
    r1_glob = q8_exec_guarded(p8_1, 333, 8, panel_stride_f4=845)
    comb2 = r0_glob.output + r1_glob.output
    results.append(MutantResult(
        "dual_q8_global_stride_on_local_buf",
        "wrong_global_vs_local_stride",
        (comb2 != exp8) or (r0_glob.oob_reads > 0) or (r1_glob.oob_reads > 0),
        f"{first_diff_f32(exp8, comb2)}; oob_reads={r0_glob.oob_reads + r1_glob.oob_reads}",
    ))

    # Wrong global vs local panel stride mutant 3: contiguous flat byte split of part instead of per-panel slice
    flat_cut = 8 * 512 * 16
    flat0 = q8_add_reference(part8[:flat_cut], 512, 8)
    flat1 = q8_add_reference(part8[flat_cut:], 333, 8)
    comb3 = flat0 + flat1
    results.append(MutantResult(
        "dual_q8_flat_contiguous_part_split",
        "wrong_global_vs_local_stride",
        comb3 != exp8,
        first_diff_f32(exp8, comb3),
    ))

    # Wrong global vs local panel stride mutant 4: 2-panel local stride on un-repacked global buffer
    g2_0 = q8_exec_guarded(part2, 3328, 2, panel_stride_f4=3328).output
    g2_1 = q8_exec_guarded(part2[3328 * 16 :], 3328, 2, panel_stride_f4=3328).output
    comb4 = g2_0 + g2_1
    results.append(MutantResult(
        "dual_q8_2p_local_stride_on_global_buf",
        "wrong_global_vs_local_stride",
        comb4 != exp2p,
        first_diff_f32(exp2p, comb4),
    ))

    # Forbidden panel-axis split (4+4 across dies): rejected by planner AND fails FP32 hash
    try:
        validate_q8_partition(845, 8, "panels", (4, 4))
        planner_rejected = False
    except ValueError:
        planner_rejected = True
    split44_gr = q8_exec_guarded(part8, 845, 8, order_mode="split", split_point=4)
    results.append(MutantResult(
        "dual_q8_forbidden_panel_split_4_4",
        "reassociation",
        planner_rejected and (split44_gr.output != exp8),
        f"planner_rejected={planner_rejected}; {first_diff_f32(exp8, split44_gr.output)}",
    ))

    # 77-vector tail dropped on Die 1 in (512, 333) split (Die 1 runs only 1 block = 256 vectors)
    r1_drop_tail = q8_exec_guarded(p8_1, 333, 8, grid_x=1)
    comb_tail = q8_add_reference(p8_0, 512, 8) + r1_drop_tail.output
    results.append(MutantResult(
        "dual_q8_die1_drops_77_vector_tail",
        "77_vector_tail",
        comb_tail != exp8,
        first_diff_f32(exp8, comb_tail),
    ))

    # C4. Lifecycle fault injection (every stage on Die 0 and Die 1) + partial output & aliasing mutants
    fault_stages = [
        "ctx_create", "alloc_in0", "alloc_out", "htod", "launch",
        "sync", "guard_check", "dtoh", "free_out", "free_in0", "ctx_destroy",
    ]
    for target_dev in (0, 1):
        for stage in fault_stages:
            drv = FakeDualDriver({(target_dev, stage): "injected_fault"})
            outc = run_dual_session(drv, (0, 1), sl_q8)
            assert (not outc.ok) and (outc.output is None) and (not outc.audit_issues) and (outc.primary_error is not None), (
                f"reference dual session failed fault discipline at dev{target_dev}:{stage}: {outc}"
            )
    # Simultaneous primary + cleanup error recording check
    drv_both = FakeDualDriver({(1, "sync"): "late_sync_fail", (0, "free_out"): "cleanup_free_fail"})
    outc_both = run_dual_session(drv_both, (0, 1), sl_q8)
    assert (
        (not outc_both.ok)
        and (outc_both.output is None)
        and (outc_both.primary_error == "dev1:sync:late_sync_fail")
        and ("dev0:free_out:cleanup_free_fail" in outc_both.cleanup_errors)
        and (not outc_both.audit_issues)
    ), f"dual primary+cleanup error recording failed: {outc_both}"

    # Mutant: partial output published when Die 1 fails late at sync (Die 0 succeeded)
    bad_partial = run_dual_session(
        FakeDualDriver({(1, "sync"): "late_sync_fail"}),
        (0, 1),
        sl_q8,
        publish_partial_on_fail=True,
    )
    results.append(MutantResult(
        "dual_partial_output_on_die1_sync_fail",
        "partial_outputs",
        (bad_partial.output is not None) and (bad_partial.output != exp8),
        f"leaked {len(bad_partial.output or b'')} B partial output on fault; {first_diff_f32(exp8, bad_partial.output or b'')}",
    ))

    # Mutant: output published despite Die 1 teardown failure
    bad_td = run_dual_session(
        FakeDualDriver({(1, "ctx_destroy"): "teardown_fail"}),
        (0, 1),
        sl_q8,
        publish_on_teardown_fail=True,
    )
    # Contract requires output is None when ok is False
    results.append(MutantResult(
        "dual_publishes_output_on_teardown_fail",
        "partial_outputs",
        (not bad_td.ok) and (bad_td.output is not None),
        f"violated fail-closed contract: returned {len(bad_td.output or b'')} B despite {bad_td.primary_error}",
    ))

    # Mutant: Die 0 leaked on Die 1 late failure
    bad_leak = run_dual_session(
        FakeDualDriver({(1, "sync"): "late_sync_fail"}),
        (0, 1),
        sl_q8,
        skip_dev0_cleanup_on_dev1_fail=True,
    )
    results.append(MutantResult(
        "dual_leaks_die0_on_die1_late_fail",
        "partial_outputs",
        bool(bad_leak.audit_issues),
        f"detected leaks: {bad_leak.audit_issues}",
    ))

    # Mutant: same device ordinal (0, 0)
    bad_same_dev = run_dual_session(FakeDualDriver(), (0, 0), sl_q8, allow_same_device=False)
    results.append(MutantResult(
        "dual_same_device_ordinal_0_0",
        "cross_device_aliasing",
        (not bad_same_dev.ok) and (bad_same_dev.output is None),
        f"rejected: {bad_same_dev.primary_error}",
    ))

    # Mutant: shared context handle across devices
    bad_share_ctx = run_dual_session(FakeDualDriver(), (0, 1), sl_q8, share_ctx=True)
    results.append(MutantResult(
        "dual_shared_ctx_across_devices",
        "cross_device_aliasing",
        (not bad_share_ctx.ok) and (bad_share_ctx.output is None) and ("owned by dev0" in (bad_share_ctx.primary_error or "")),
        f"rejected: {bad_share_ctx.primary_error}",
    ))

    # Mutant: cross-device pointer aliasing (Die 0 handle passed to Die 1)
    bad_alias_ptr = run_dual_session(FakeDualDriver(), (0, 1), sl_q8, alias_dev0_ptr_to_dev1=True)
    results.append(MutantResult(
        "dual_cross_device_ptr_aliasing",
        "cross_device_aliasing",
        (not bad_alias_ptr.ok) and (bad_alias_ptr.output is None) and ("owned by (dev0" in (bad_alias_ptr.primary_error or "")),
        f"rejected: {bad_alias_ptr.primary_error}",
    ))

    # Mutant: kernel output buffer overflow smashes post_guard on Die 1
    sl_guard_smash = (
        sl_q8[0],
        ([p8_1], 333 * 16, lambda bufs: q8_add_reference(bufs[0], 333, 8) + b"\xFF" * 16),
    )
    bad_guard = run_dual_session(FakeDualDriver(), (0, 1), sl_guard_smash)
    results.append(MutantResult(
        "dual_die1_guard_overflow_suppressed",
        "partial_outputs",
        (not bad_guard.ok) and (bad_guard.output is None) and ("canary_corrupted" in (bad_guard.primary_error or "")) and (not bad_guard.audit_issues),
        f"rejected and cleaned: {bad_guard.primary_error}",
    ))

    return results, blind_spot_control


def cross_check_repo_oracles() -> Dict[str, str]:
    """Optional cross-check against validation/panels.py and validation/pointwise.py."""
    report: Dict[str, str] = {}

    def load_mod(name: str, path: pathlib.Path):
        spec = importlib.util.spec_from_file_location(name, str(path))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    panels_mod = load_mod("_repo_panels", REPO_ROOT / "validation" / "panels.py")
    for sname, spec in Q8_SHAPES.items():
        assert panels_mod.geometry(spec["m"], spec["n"], spec["k"]) == q8_geometry(spec["m"], spec["n"], spec["k"])
        part = make_q8_panels_input(sname)
        got_repo = panels_mod.reference(part, spec["fours"], spec["panels"])
        got_indep = q8_add_reference(part, spec["fours"], spec["panels"])
        assert got_repo == got_indep, f"oracle divergence on {sname}"
        report[sname] = f"EXACT MATCH ({sha256_hex(got_indep)[:16]}...)"

    pw_mod = load_mod("_repo_pointwise", REPO_ROOT / "validation" / "pointwise.py")
    q_r, sc_r, x_r = pw_mod.inputs()
    q_i, sc_i, x_i = make_pointwise_inputs(513)
    assert (q_r, sc_r, x_r) == (q_i, sc_i, x_i)
    for op in POINTWISE_ENTRIES:
        got_repo = pw_mod.expected(op, q_r, sc_r, x_r)
        got_indep = pointwise_reference(op, q_i, sc_i, x_i)
        assert got_repo == got_indep, f"pointwise divergence on {op}"
        assert pw_mod.matches(op, got_indep)
        report[f"pointwise_{op}_513"] = f"EXACT MATCH ({sha256_hex(got_indep)[:16]}...)"

    return report


def emit_input_bytes(case_name: str, out_path: pathlib.Path) -> None:
    if ":" in case_name:
        base, split_label, side = case_name.split(":")
        if side not in ("dev0", "dev1"):
            raise SystemExit(f"side must be dev0 or dev1, got {side!r}")
        if base in Q8_SHAPES:
            spec = Q8_SHAPES[base]
            f0, f1 = (int(x) for x in split_label.split("_"))
            validate_q8_partition(spec["fours"], spec["panels"], "output_vectors", (f0, f1))
            part = make_q8_panels_input(base)
            data = q8_slice_panels_by_vectors(part, spec["fours"], spec["panels"], 0 if side == "dev0" else f0, f0 if side == "dev0" else f1)
        elif base in ("swap_2blk_128", "swap_3blk_192"):
            nblk = 2 if base == "swap_2blk_128" else 3
            s0, s1 = (int(x) for x in split_label.split("_"))
            validate_swap_partition(nblk * 64, (s0, s1))
            inp = make_swap_input(nblk)
            data = inp[: s0 * 4] if side == "dev0" else inp[s0 * 4 :]
        else:
            raise SystemExit(f"unsupported sliced input case: {case_name}")
    elif case_name == "swap_1blk_64":
        data = make_swap_input(1)
    elif case_name == "swap_2blk_128":
        data = make_swap_input(2)
    elif case_name == "swap_3blk_192":
        data = make_swap_input(3)
    elif case_name in Q8_SHAPES:
        data = make_q8_panels_input(case_name)
    else:
        raise SystemExit(f"unknown input case: {case_name}")
    out_path.write_bytes(data)
    print(f"wrote {len(data)} B sha256={sha256_hex(data)} -> {out_path}")


def check_candidate_output(case_name: str, out_path: pathlib.Path, manifest: dict) -> int:
    cases = manifest["cases"]
    actual = out_path.read_bytes()
    actual_sha = sha256_hex(actual)
    if ":" in case_name:
        base, split_label, side = case_name.split(":")
        if base not in cases or side not in ("dev0", "dev1"):
            print(f"ERROR: unknown sliced case {case_name!r}", file=sys.stderr)
            return 2
        sp = cases[base].get("dual_splits", {}).get(split_label)
        if not sp:
            print(f"ERROR: unknown split {split_label!r} for {base!r}", file=sys.stderr)
            return 2
        exp_sha = sp[f"{side}_out_sha256"]
        if actual_sha != exp_sha:
            print(f"FAIL {case_name}: expected sha256={exp_sha}, got {actual_sha} ({len(actual)} B)", file=sys.stderr)
            return 1
        print(f"PASS {case_name}: {len(actual)} B sha256={actual_sha}")
        return 0
    if case_name not in cases:
        print(f"ERROR: unknown case {case_name!r}; known: {sorted(cases)}", file=sys.stderr)
        return 2
    entry = cases[case_name]
    if len(actual) != entry["output_bytes"] or actual_sha != entry["output_sha256"]:
        print(
            f"FAIL {case_name}: expected {entry['output_bytes']} B ({entry['output_sha256']}), "
            f"got {len(actual)} B ({actual_sha})",
            file=sys.stderr,
        )
        return 1
    print(f"PASS {case_name}: {len(actual)} B sha256={actual_sha}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Independent K80 expanded CPU acceptance challenge suite")
    ap.add_argument("--selftest", action="store_true", help="Run full oracle, manifest, cross-check, and mutant sensitivity suite")
    ap.add_argument("--dump-manifest", action="store_true", help="Print JSON manifest to stdout")
    ap.add_argument("--swap-cubin", type=pathlib.Path, default=DEFAULT_SWAP_CUBIN, help="Path to swap.cubin to check")
    ap.add_argument("--check-swap-cubin", type=pathlib.Path, help="Verify a candidate swap cubin ELF/SASS structure")
    ap.add_argument("--emit-input", nargs=2, metavar=("CASE", "OUT_PATH"), help="Materialize a deterministic recipe input to scratch")
    ap.add_argument("--check-output", nargs=2, metavar=("CASE", "CANDIDATE_OUT"), help="Verify a candidate output file against manifest.json")
    args = ap.parse_args(argv)

    if args.check_swap_cubin:
        data = args.check_swap_cubin.read_bytes()
        errs = inspect_swap_cubin(data)
        sha = sha256_hex(data)
        if errs:
            print(f"FAIL swap.cubin ({len(data)} B, sha256={sha}):", file=sys.stderr)
            for e in errs:
                print(f"  - {e}", file=sys.stderr)
            return 1
        exact_ref = sha == SWAP_CUBIN_EXPECTED_SHA256
        print(f"PASS structural checks ({len(data)} B, sha256={sha}, exact_ref_match={exact_ref})")
        return 0

    if args.emit_input:
        emit_input_bytes(args.emit_input[0], pathlib.Path(args.emit_input[1]))
        return 0

    if args.check_output:
        manifest = json.loads(MANIFEST_PATH.read_text())
        return check_candidate_output(args.check_output[0], pathlib.Path(args.check_output[1]), manifest)

    cases = build_challenge_cases()
    manifest_obj = {
        "schema_version": 1,
        "verdict": "ACCEPTANCE_SUITE_ONLY_NO_CANDIDATE_SIGNED_OFF",
        "swap_reference_cubin": {
            "bytes": SWAP_CUBIN_EXPECTED_SIZE,
            "sha256": SWAP_CUBIN_EXPECTED_SHA256,
            "shf_barriers": 1,
            "regcount": 12,
            "shared_bytes": SWAP_SHARED_BYTES,
            "param_cbank_size": 16,
            "constant0_size": 0x150,
            "text_size": 0xC0,
        },
        "cases": cases,
    }

    if args.dump_manifest:
        print(json.dumps(manifest_obj, indent=2, sort_keys=True))
        return 0

    if args.selftest or not any(vars(args).values()):
        # Verify frozen hashes match if manifest.json exists
        if MANIFEST_PATH.exists():
            frozen = json.loads(MANIFEST_PATH.read_text())
            if frozen != manifest_obj:
                print("FAIL: recomputed manifest drifted from frozen manifest.json!", file=sys.stderr)
                return 1
            print(f"PASS frozen manifest match ({len(cases)} cases)")
        else:
            print(f"INFO built {len(cases)} cases (no manifest.json yet)")

        if FROZEN_EXPECTED_HASHES:
            for cname, expected_sha in FROZEN_EXPECTED_HASHES.items():
                got_sha = cases[cname]["output_sha256"]
                if got_sha != expected_sha:
                    print(f"FAIL frozen constant mismatch on {cname}: {got_sha} != {expected_sha}", file=sys.stderr)
                    return 1
            print(f"PASS frozen literal hash table ({len(FROZEN_EXPECTED_HASHES)} entries)")

        xcheck = cross_check_repo_oracles()
        print(f"PASS independent vs repo oracle cross-check ({len(xcheck)} checks):")
        for k, v in xcheck.items():
            print(f"  {k}: {v}")

        mutants, blind_spot = run_mutant_sensitivity(args.swap_cubin)
        uncaught = [m for m in mutants if not m.caught]
        by_cat_tot: Dict[str, int] = {}
        by_cat_ok: Dict[str, int] = {}
        for m in mutants:
            by_cat_tot[m.category] = by_cat_tot.get(m.category, 0) + 1
            if m.caught:
                by_cat_ok[m.category] = by_cat_ok.get(m.category, 0) + 1

        print(f"Mutant sensitivity: {len(mutants) - len(uncaught)}/{len(mutants)} caught across {len(by_cat_tot)} defect classes")
        for cat in sorted(by_cat_tot):
            print(f"  {cat}: {by_cat_ok.get(cat, 0)}/{by_cat_tot[cat]} caught")
        for m in mutants:
            status = "CAUGHT" if m.caught else "MISSED"
            print(f"  [{status}] {m.name} ({m.category}): {m.detail}")
        print(f"  [CALIBRATED BLIND SPOT: caught={blind_spot.caught}] {blind_spot.name}: {blind_spot.detail}")

        if blind_spot.caught:
            print("FAIL: calibrated blind-spot control unexpectedly caught!", file=sys.stderr)
            return 1
        if uncaught:
            print(f"FAIL: {len(uncaught)} mutants were NOT caught!", file=sys.stderr)
            return 1
        print("ALL INDEPENDENT ACCEPTANCE SUITE CHECKS PASSED (NO CANDIDATES REVIEWED OR SIGNED OFF)")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
