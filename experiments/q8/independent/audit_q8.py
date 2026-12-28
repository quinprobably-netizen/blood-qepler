#!/usr/bin/env python3
"""Independent reader and interpreter of the Q8 cubins, Python standard library only.

It shares no code with experiments/q8, its oracle or validation/panels.py.

  parse_cubin             ELF64 and NVIDIA's metadata, with every instruction decoded from the raw sm_37 words
  cross_check_sass_listing  the decoded instructions against the listing
  execute_decoded_cubin   an interpreter driven by the binary, with exact binary32 sums and optional FTZ
  exact_oracle_reduce     the expected sums from left to right, in five rounding modes
  make_adversarial_corpus subnormals, signed zeros, ties and overflow
"""
from __future__ import annotations

import dataclasses
import decimal
import hashlib
import importlib.util
import json
import math
import pathlib
import re
import struct
import subprocess
import sys
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple


U32 = struct.Struct("<I")
U64 = struct.Struct("<Q")
F32 = struct.Struct("<f")
F32X4 = struct.Struct("<4f")
M32 = 0xFFFFFFFF
M64 = 0xFFFFFFFFFFFFFFFF

# Exact integer-based IEEE-754 binary32 arithmetic (scaled by 2^149).
# Every finite IEEE-754 binary32 value is an EXACT integer multiple of 2^-149,
# so exact addition is a single arbitrary-precision Python integer sum with zero
# precision-context bugs, zero double rounding, and zero struct OverflowError.


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def u32_to_exact_int(bits: int) -> Tuple[str, int, Optional[int]]:
    """Decode IEEE-754 binary32 bits -> (kind, sign, exact_scaled_int).
    exact_scaled_int represents value * 2^149 exactly.
    kind in {'zero', 'subnormal', 'normal', 'inf', 'nan'}.
    """
    sign = (bits >> 31) & 1
    exp = (bits >> 23) & 0xFF
    frac = bits & 0x7FFFFF
    if exp == 0xFF:
        return ("inf", sign, None) if frac == 0 else ("nan", sign, None)
    if exp == 0:
        if frac == 0:
            return ("zero", sign, 0)
        return ("subnormal", sign, -frac if sign else frac)
    mant = (1 << 23) | frac
    scaled = mant << (exp - 1)  # mant * 2^(exp - 150) * 2^149 = mant * 2^(exp - 1)
    return ("normal", sign, -scaled if sign else scaled)


def flush_subnormal_u32(bits: int) -> int:
    """PTX sm_37 FTZ flush: subnormal -> sign-preserving zero; all others unchanged."""
    if (bits & 0x7F800000) == 0 and (bits & 0x007FFFFF) != 0:
        return bits & 0x80000000
    return bits


def exact_int_to_f32_bits(exact: int, rounding: str = "RN", ftz: bool = False) -> int:
    """Round an exact non-zero integer (= value * 2^149) to IEEE-754 binary32 bits
    under RN/RZ/RU/RD/RNA. Handles normal, subnormal, underflow, and overflow to +-Inf.
    """
    assert exact != 0
    neg = exact < 0
    sign_bit = 0x80000000 if neg else 0
    mag = -exact if neg else exact

    bitlen = mag.bit_length()
    exp = (bitlen - 1) - 149  # exact floor(log2(|value|))

    if exp < -126:
        # Already an exact multiple of 2^-149 (subnormal range); no fractional remainder!
        assert mag < (1 << 23)
        return sign_bit if ftz else (sign_bit | mag)

    ulp_shift = bitlen - 24  # >= 0; ULP = 2^(exp - 23) = 2^(ulp_shift - 149)
    q = mag >> ulp_shift
    rem = mag & ((1 << ulp_shift) - 1) if ulp_shift > 0 else 0
    half = 1 << (ulp_shift - 1) if ulp_shift > 0 else 0

    inc = False
    if rem != 0:
        if rounding == "RN":
            if rem > half or (rem == half and (q & 1) == 1):
                inc = True
        elif rounding == "RNA":
            if rem >= half:
                inc = True
        elif rounding == "RZ":
            inc = False
        elif rounding == "RU":
            inc = not neg
        elif rounding == "RD":
            inc = neg
        else:
            raise ValueError(f"unknown rounding {rounding}")
    if inc:
        q += 1

    if q == (1 << 24):
        q >>= 1
        exp += 1
    if exp > 127:
        if rounding == "RZ" or (rounding == "RU" and neg) or (rounding == "RD" and not neg):
            return sign_bit | 0x7F7FFFFF  # max finite
        return sign_bit | 0x7F800000  # +-Inf
    biased = exp + 127
    frac = q & 0x7FFFFF
    return sign_bit | (biased << 23) | frac


def f32_add_bits(a: int, b: int, *, rounding: str = "RN", ftz: bool = False) -> int:
    """Independent exact IEEE-754 binary32 addition on raw uint32 bit patterns."""
    if ftz:
        a = flush_subnormal_u32(a)
        b = flush_subnormal_u32(b)
    ka, sa, va = u32_to_exact_int(a)
    kb, sb, vb = u32_to_exact_int(b)
    if ka == "nan" or kb == "nan":
        return 0x7FFFFFFF  # GK210 canonical qNaN
    if ka == "inf" and kb == "inf":
        if sa != sb:
            return 0x7FFFFFFF  # +Inf + -Inf -> canonical qNaN
        return (sa << 31) | 0x7F800000
    if ka == "inf":
        return (sa << 31) | 0x7F800000
    if kb == "inf":
        return (sb << 31) | 0x7F800000
    assert va is not None and vb is not None
    exact = va + vb
    if exact == 0:
        if ka == "zero" and kb == "zero":
            if sa == 1 and sb == 1:
                return 0x80000000
            if rounding == "RD" and (sa == 1 or sb == 1):
                return 0x80000000
            return 0x00000000
        return 0x80000000 if rounding == "RD" else 0x00000000
    return exact_int_to_f32_bits(exact, rounding=rounding, ftz=ftz)


def pack_f32_bits(x: float) -> int:
    return U32.unpack(F32.pack(x))[0]


# =============================================================================
# 1. INDEPENDENT ELF64 + NVIDIA ABI PARSER & RAW SM_37 BINARY SASS DECODER
# =============================================================================

@dataclasses.dataclass
class DecodedInst:
    offset: int
    raw: int
    pred: Optional[int]      # None if unconditional (PT), else 0..6
    pred_neg: bool
    op: str
    args: Tuple[object, ...]
    ftz: bool = False


@dataclasses.dataclass
class ParsedCubin:
    path: pathlib.Path
    size: int
    sha256: str
    entry: str
    elf_flags: int
    abi_version: int
    regcount_shinfo: int
    regcount_nvinfo: int
    shf_barriers: int
    shared_bytes: int
    const0_size: int
    const0_all_zero: bool
    text_offset: int
    text_size: int
    text_bytes: bytes
    nvinfo_global: List[Tuple[int, object]]
    nvinfo_entry: List[Tuple[int, object]]
    s2r_ctaid_offsets: List[int]
    exit_offsets: List[int]
    reqntid: Optional[Tuple[int, int, int]]
    param_cbank_size: Optional[int]
    kparams: List[Tuple[int, int, int]]
    control_words: List[Tuple[int, int]]
    instructions: Dict[int, DecodedInst]
    fadd_words: List[Tuple[int, int, bool]]  # (offset, raw, ftz_bit)
    errors: List[str]


def decode_sm37_word(offset: int, word: int) -> DecodedInst:
    """Decode one 64-bit Kepler sm_37 instruction word directly from binary bits.

    Covers the exact instruction subset emitted for Q8 panel reduction plus
    control-flow/padding and detects any unexpected modifier bits (including FTZ
    bit 47 on FADD, rounding mode bits, saturation, negation/abs modifiers, etc.).
    """
    # Exact match for fixed instructions first
    if word == 0x18000000001C003C:
        return DecodedInst(offset, word, None, False, "EXIT", ())
    if word == 0x180000000000003C:
        return DecodedInst(offset, word, 0, False, "EXIT", ())
    if word == 0x85800000001C3C02:
        return DecodedInst(offset, word, None, False, "NOP", ())
    if word == 0x12007FFFFC1C003C:
        return DecodedInst(offset, word, None, False, "BRA_SELF", (offset,))

    rd = (word >> 2) & 0xFF
    ra = (word >> 10) & 0xFF
    pred_field = (word >> 18) & 0xF  # 7 = PT, 0 = P0, 8 = !P0, etc.
    pred = None if pred_field == 7 else (pred_field & 0x7)
    pred_neg = bool(pred_field & 0x8) if pred is not None else False

    # Check fixed non-operand mask bits for every instruction form so NO rogue
    # modifier bit (e.g. FTZ, .SAT, .RZ, .RU, .RD, .NEG, .ABS, wrong CC) can slip through.

    # MOV Rd, c[0x0][imm14*4]
    if (word & ~((0xFF << 2) | (0x3FFF << 23))) == 0x64C03C00001C0002:
        c_off = ((word >> 23) & 0x3FFF) * 4
        return DecodedInst(offset, word, None, False, "MOV_C", (rd, c_off))

    # S2R Rd, SR_CTAID.X / SR_TID.X
    if (word & ~(0xFF << 2)) == 0x86400000129C0002:
        return DecodedInst(offset, word, None, False, "S2R", (rd, "SR_CTAID.X"))
    if (word & ~(0xFF << 2)) == 0x86400000109C0002:
        return DecodedInst(offset, word, None, False, "S2R", (rd, "SR_TID.X"))

    # MOV32I Rd, imm32
    if (word & ~((0xFF << 2) | (0xFFFFFFFF << 23))) == 0x74000000001FC002:
        imm32 = (word >> 23) & 0xFFFFFFFF
        return DecodedInst(offset, word, None, False, "MOV32I", (rd, imm32))

    # IMAD Rd, Ra, imm19, Rc
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0x7FFFF << 23) | (0xFF << 42))) == 0xA1080000001C0001:
        imm19 = (word >> 23) & 0x7FFFF
        rc = (word >> 42) & 0xFF
        return DecodedInst(offset, word, None, False, "IMAD_IMM", (rd, ra, imm19, rc))

    # ISETP.GE.U32.AND P0, PT, Ra, imm19, PT
    if (word & ~((0xFF << 10) | (0x7FFFF << 23))) == 0xB3601C00001C001D:
        imm19 = (word >> 23) & 0x7FFFF
        return DecodedInst(offset, word, None, False, "ISETP_GE_U32", (0, ra, imm19))

    # ISCADD Rd.CC, Ra, c[0x0][imm14*4], 0x4
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0x3FFF << 23))) == 0x60C41000001C0002:
        c_off = ((word >> 23) & 0x3FFF) * 4
        return DecodedInst(offset, word, None, False, "ISCADD_CC_4", (rd, ra, c_off))

    # IMAD.U32.U32.HI.X Rd, Ra, Rc, c[0x0][imm14*4]
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0x3FFF << 23) | (0xFF << 42))) == 0x92100000001C0002:
        c_off = ((word >> 23) & 0x3FFF) * 4
        rc = (word >> 42) & 0xFF
        return DecodedInst(offset, word, None, False, "IMAD_U32_HI_X", (rd, ra, rc, c_off))

    # LD.E.128 Rd, [Ra + imm24]
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0xFFFFFF << 23))) == 0xC6800000001C0000:
        imm24 = (word >> 23) & 0xFFFFFF
        if imm24 & 0x800000:
            imm24 -= 0x1000000
        return DecodedInst(offset, word, None, False, "LD_E_128", (rd, ra, imm24))

    # ST.E.128 [Ra + imm24], Rd
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0xFFFFFF << 23))) == 0xE6800000001C0000:
        imm24 = (word >> 23) & 0xFFFFFF
        if imm24 & 0x800000:
            imm24 -= 0x1000000
        return DecodedInst(offset, word, None, False, "ST_E_128", (ra, imm24, rd))

    # FADD / FADD.FTZ Rd, Ra, Rb (strictly RN, no .SAT, no .NEG, no .ABS)
    # Bit 47 (0x8000_0000_0000) is the Kepler sm_37 FTZ modifier!
    if (word & ~((0xFF << 2) | (0xFF << 10) | (0xFF << 23) | (1 << 47))) == 0xE2C00000001C0002:
        rb = (word >> 23) & 0xFF
        ftz = bool((word >> 47) & 1)
        return DecodedInst(offset, word, None, False, "FADD", (rd, ra, rb), ftz=ftz)

    raise ValueError(f"Unrecognized or unexpected-modifier sm_37 instruction at 0x{offset:04x}: 0x{word:016x}")


def parse_nvinfo(blob: bytes) -> List[Tuple[int, object]]:
    out: List[Tuple[int, object]] = []
    i = 0
    while i < len(blob):
        fmt, tag, val = struct.unpack_from("<2BH", blob, i)
        i += 4
        if fmt == 3:
            out.append((tag, val))
        elif fmt == 4:
            if val % 4 != 0 or i + val > len(blob):
                raise ValueError(f"malformed nvinfo fmt=4 tag=0x{tag:x} len={val}")
            out.append((tag, struct.unpack_from(f"<{val // 4}I", blob, i)))
            i += val
        else:
            raise ValueError(f"unexpected nvinfo fmt={fmt} tag=0x{tag:x}")
    return out


def parse_cubin(path: pathlib.Path, expected_entry: str) -> ParsedCubin:
    data = path.read_bytes()
    errors: List[str] = []
    if len(data) < 64 or data[:4] != b"\x7fELF":
        raise ValueError(f"{path}: not an ELF file")
    e_class, e_data, e_ver, e_osabi, e_abiver = data[4], data[5], data[6], data[7], data[8]
    if (e_class, e_data, e_ver, e_osabi, e_abiver) != (2, 1, 1, 0x33, 7):
        errors.append(f"unexpected e_ident={(e_class, e_data, e_ver, e_osabi, e_abiver)}")

    etype, emach, evers, eentry, ephoff, eshoff, eflags, ehsz, ephent, ephnum, eshent, eshnum, eshstr = (
        struct.unpack_from("<2HI3QI6H", data, 16)
    )
    if (etype, emach, evers, eentry, eflags) != (2, 190, 0x72, 0, 0x250525):
        errors.append(f"unexpected ELF header tuple {(etype, emach, evers, eentry, hex(eflags))}")
    if (ehsz, ephent, ephnum, eshent, eshnum) != (64, 56, 3, 64, 9):
        errors.append(f"unexpected table dims {(ehsz, ephent, ephnum, eshent, eshnum)}")

    shdrs = [struct.unpack_from("<2I4Q2I2Q", data, eshoff + 64 * i) for i in range(eshnum)]
    shstr_off, shstr_sz = shdrs[eshstr][4], shdrs[eshstr][5]
    shstr = data[shstr_off : shstr_off + shstr_sz]

    def cstr(blob: bytes, off: int) -> str:
        end = blob.index(0, off)
        return blob[off:end].decode("ascii")

    secs: Dict[str, Tuple[int, tuple]] = {}
    for idx, sh in enumerate(shdrs):
        if idx == 0:
            continue
        name = cstr(shstr, sh[0])
        secs[name] = (idx, sh)

    text_sec_name = f".text.{expected_entry}"
    bank_sec_name = f".nv.constant0.{expected_entry}"
    info_sec_name = f".nv.info.{expected_entry}"
    shared_sec_name = f".nv.shared.{expected_entry}"

    for req in (".shstrtab", ".strtab", ".symtab", ".nv.info", info_sec_name, ".nv.rel.action", bank_sec_name, text_sec_name):
        if req not in secs:
            errors.append(f"missing section {req}")
    if shared_sec_name in secs:
        shared_bytes = secs[shared_sec_name][1][5]
    else:
        shared_bytes = 0

    def sec_bytes(name: str) -> bytes:
        _, sh = secs[name]
        return data[sh[4] : sh[4] + sh[5]]

    text_idx, text_sh = secs[text_sec_name]
    bank_idx, bank_sh = secs[bank_sec_name]
    text_bytes = sec_bytes(text_sec_name)
    bank_bytes = sec_bytes(bank_sec_name)

    regcount_shinfo = (text_sh[7] >> 24) & 0xFF
    shf_barriers = (text_sh[2] >> 20) & 0x7F
    if (text_sh[7] & 0xFFFFFF) != 4:
        errors.append(f".text sh_info symidx={text_sh[7] & 0xFFFFFF} != 4")

    # Symbol table check
    symtab = sec_bytes(".symtab")
    strtab = sec_bytes(".strtab")
    syms = [struct.unpack_from("<I2BH2Q", symtab, 24 * i) for i in range(len(symtab) // 24)]
    if len(syms) != 5:
        errors.append(f"symtab count {len(syms)} != 5")
    else:
        entry_name = cstr(strtab, syms[4][0])
        if entry_name != expected_entry or syms[4][1:] != (0x12, 0x10, text_idx, 0, len(text_bytes)):
            errors.append(f"entry sym mismatch: name={entry_name}, fields={syms[4][1:]}")

    # Program headers check
    phdrs = [struct.unpack_from("<2I6Q", data, ephoff + 56 * i) for i in range(ephnum)]
    exp_phdrs = [
        (6, 5, ephoff, 0, 0, 168, 168, 8),
        (1, 5, bank_sh[4], 0, 0, (text_sh[4] + text_sh[5]) - bank_sh[4], (text_sh[4] + text_sh[5]) - bank_sh[4], 8),
        (1, 6, 0, 0, 0, 0, 0, 8),
    ]
    if phdrs != exp_phdrs:
        errors.append(f"program headers mismatch: {phdrs} != {exp_phdrs}")

    nvinfo_global = parse_nvinfo(sec_bytes(".nv.info"))
    nvinfo_entry = parse_nvinfo(sec_bytes(info_sec_name))

    regcount_nvinfo = -1
    for tag, val in nvinfo_global:
        if tag == 0x2F and isinstance(val, tuple) and len(val) == 2 and val[0] == 4:
            regcount_nvinfo = val[1]
    if regcount_nvinfo != regcount_shinfo:
        errors.append(f"regcount mismatch: sh_info={regcount_shinfo} vs .nv.info={regcount_nvinfo}")

    s2r_offsets: List[int] = []
    exit_offsets: List[int] = []
    reqntid: Optional[Tuple[int, int, int]] = None
    param_cbank_size: Optional[int] = None
    kparams: List[Tuple[int, int, int]] = []
    for tag, val in nvinfo_entry:
        if tag == 0x1D and isinstance(val, tuple):
            s2r_offsets = list(val)
        elif tag == 0x1C and isinstance(val, tuple):
            exit_offsets = list(val)
        elif tag == 0x10 and isinstance(val, tuple) and len(val) == 3:
            reqntid = val  # type: ignore[assignment]
        elif tag == 0x19 and isinstance(val, int):
            param_cbank_size = val
        elif tag == 0x17 and isinstance(val, tuple) and len(val) == 3:
            kparams.append(val)  # type: ignore[arg-type]

    # Decode raw .text section words
    control_words: List[Tuple[int, int]] = []
    instructions: Dict[int, DecodedInst] = {}
    fadd_words: List[Tuple[int, int, bool]] = []

    if len(text_bytes) % 64 != 0:
        errors.append(f".text size {len(text_bytes)} not 64B-aligned")

    # Note: in Kepler sm_37, each 64-byte instruction bundle starts with a 64-bit
    # scheduling control word at offset % 64 == 0, followed by 7 instructions.
    # For q8_panels8 (49 live instructions = exactly 7 full bundles 0x00..0x1bf),
    # ptxas appends unreachable BRA self + 7 NOPs starting right at 0x1c0 without
    # a bundle control word (since 0x1c0 is past EXIT). We detect that explicitly!
    for off in range(0, len(text_bytes), 8):
        word, = U64.unpack_from(text_bytes, off)
        if off % 64 == 0:
            if word == 0x12007FFFFC1C003C:
                # Unreachable post-EXIT BRA self placed at 64B boundary by ptxas
                inst = decode_sm37_word(off, word)
                instructions[off] = inst
            else:
                control_words.append((off, word))
        else:
            inst = decode_sm37_word(off, word)
            instructions[off] = inst
            if inst.op == "FADD":
                fadd_words.append((off, word, inst.ftz))

    # Cross-check metadata offsets against decoded instructions
    decoded_s2r_ctaid = sorted(
        off for off, ins in instructions.items() if ins.op == "S2R" and ins.args[1] == "SR_CTAID.X"
    )
    decoded_exits = sorted(off for off, ins in instructions.items() if ins.op == "EXIT")
    if decoded_s2r_ctaid != s2r_offsets:
        errors.append(f"S2R CTAID metadata {s2r_offsets} != decoded {decoded_s2r_ctaid}")
    if decoded_exits != exit_offsets:
        errors.append(f"EXIT metadata {exit_offsets} != decoded {decoded_exits}")

    return ParsedCubin(
        path=path,
        size=len(data),
        sha256=sha256_hex(data),
        entry=expected_entry,
        elf_flags=eflags,
        abi_version=e_abiver,
        regcount_shinfo=regcount_shinfo,
        regcount_nvinfo=regcount_nvinfo,
        shf_barriers=shf_barriers,
        shared_bytes=shared_bytes,
        const0_size=len(bank_bytes),
        const0_all_zero=(bank_bytes == bytes(len(bank_bytes))),
        text_offset=text_sh[4],
        text_size=text_sh[5],
        text_bytes=text_bytes,
        nvinfo_global=nvinfo_global,
        nvinfo_entry=nvinfo_entry,
        s2r_ctaid_offsets=s2r_offsets,
        exit_offsets=exit_offsets,
        reqntid=reqntid,
        param_cbank_size=param_cbank_size,
        kparams=kparams,
        control_words=control_words,
        instructions=instructions,
        fadd_words=fadd_words,
        errors=errors,
    )


def cross_check_sass_listing(parsed: ParsedCubin, sass_path: pathlib.Path) -> List[str]:
    """Verify every instruction word in cuobjdump .sass matches raw .text bytes."""
    text = sass_path.read_text()
    errs: List[str] = []
    # Match lines like /*0008*/ ... /* 0x64c03c00089c0006 */
    inst_re = re.compile(r"/\*([0-9a-f]{4})\*/.*?/\*\s*0x([0-9a-f]{16})\s*\*/")
    found_insts: Dict[int, int] = {}
    for off_hex, word_hex in inst_re.findall(text):
        off = int(off_hex, 16)
        word = int(word_hex, 16)
        found_insts[off] = word
        actual, = U64.unpack_from(parsed.text_bytes, off)
        if actual != word:
            errs.append(f"sass/bin mismatch at 0x{off:04x}: sass=0x{word:016x}, bin=0x{actual:016x}")
    if set(found_insts) != set(parsed.instructions):
        errs.append(f"instruction offset set mismatch: sass={len(found_insts)}, bin={len(parsed.instructions)}")
    # Also check control-word comments appear in order
    ctrl_re = re.compile(r"^\s+/\*\s*0x([0-9a-f]{16})\s*\*/\s*$", re.M)
    found_ctrls = [int(h, 16) for h in ctrl_re.findall(text)]
    bin_ctrls = [w for _, w in parsed.control_words]
    if found_ctrls != bin_ctrls:
        errs.append(f"control words mismatch: sass={found_ctrls} vs bin={bin_ctrls}")
    return errs


# =============================================================================
# 2. INDEPENDENT BINARY-DRIVEN SM_37 INTERPRETER (NO CUOBJDUMP TEXT)
# =============================================================================

PART_CANARY_WORD = 0x7FBADBAD  # signaling NaN
OUT_CANARY_WORD = 0xA55A5AA5   # distinct non-NaN canary so part-guard poison cannot match out-guard
GUARD_BYTES = 4096


@dataclasses.dataclass
class ExecReport:
    ok: bool
    output: bytes
    error: Optional[str]
    threads_run: int
    vectors_written: int
    last_block_writes: int
    max_reg: int
    part_guard_ok: bool
    out_guard_ok: bool
    part_intact: bool
    oob_loads: int
    oob_stores: int
    duplicate_stores: int
    r1_preserved_all_threads: bool


def execute_decoded_cubin(
    parsed: ParsedCubin,
    part_bytes: bytes,
    out_len: int,
    *,
    grid_x: int,
    block_x: int = 256,
    part_base: Optional[int] = None,
    out_base: Optional[int] = None,
    rounding: str = "RN",
    force_ftz: Optional[bool] = None,
) -> ExecReport:
    """Execute decoded binary sm_37 instructions on guarded memory buffers."""
    if part_base is None:
        # Cross 4 GiB boundary inside part
        part_base = (0x3_0000_0000 - (len(part_bytes) // 2)) & ~0xF
    if out_base is None:
        # Cross 4 GiB boundary inside out
        out_base = (0x5_0000_0000 - (out_len // 2)) & ~0xF

    part_guard = U32.pack(PART_CANARY_WORD) * (GUARD_BYTES // 4)
    out_guard = U32.pack(OUT_CANARY_WORD) * (GUARD_BYTES // 4)
    part_buf = bytearray(part_guard + part_bytes + part_guard)
    out_init = U32.pack(0xCAFEBABE) * (out_len // 4)
    out_buf = bytearray(out_guard + out_init + out_guard)

    p_lo = part_base - GUARD_BYTES
    p_hi = part_base + len(part_bytes) + GUARD_BYTES
    y_lo = out_base - GUARD_BYTES
    y_hi = out_base + out_len + GUARD_BYTES

    cb = {
        0x44: 0x12345678,
        0x140: part_base & M32,
        0x144: (part_base >> 32) & M32,
        0x148: out_base & M32,
        0x14C: (out_base >> 32) & M32,
    }

    oob_loads = 0
    oob_stores = 0
    duplicate_stores = 0
    stores: Dict[int, int] = {}
    max_reg = -1
    r1_all_ok = True
    first_err: Optional[str] = None

    def load128(addr: int) -> Tuple[int, int, int, int]:
        nonlocal oob_loads, first_err
        if addr % 16 != 0:
            oob_loads += 1
            first_err = first_err or f"misaligned load at {addr:#x}"
            return (0, 0, 0, 0)
        if part_base <= addr and addr + 16 <= part_base + len(part_bytes):
            off = addr - p_lo
            return struct.unpack_from("<4I", part_buf, off)
        oob_loads += 1
        if p_lo <= addr and addr + 16 <= p_hi:
            first_err = first_err or f"load hit part guard at {addr:#x}"
            return struct.unpack_from("<4I", part_buf, addr - p_lo)
        first_err = first_err or f"load outside allocation at {addr:#x}"
        return (0, 0, 0, 0)

    def store128(addr: int, vals: Tuple[int, int, int, int], bid: int) -> None:
        nonlocal oob_stores, duplicate_stores, first_err
        if addr % 16 != 0:
            oob_stores += 1
            first_err = first_err or f"misaligned store at {addr:#x}"
            return
        if addr in stores:
            duplicate_stores += 1
            first_err = first_err or f"duplicate store at {addr:#x}"
        stores[addr] = bid
        if out_base <= addr and addr + 16 <= out_base + out_len:
            struct.pack_into("<4I", out_buf, addr - y_lo, *vals)
            return
        oob_stores += 1
        if y_lo <= addr and addr + 16 <= y_hi:
            struct.pack_into("<4I", out_buf, addr - y_lo, *vals)
            first_err = first_err or f"store hit out guard at {addr:#x}"
            return
        if p_lo <= addr and addr + 16 <= p_hi:
            struct.pack_into("<4I", part_buf, addr - p_lo, *vals)
            first_err = first_err or f"store hit part buffer at {addr:#x}"
            return
        first_err = first_err or f"store outside allocation at {addr:#x}"

    insts = parsed.instructions
    threads_run = 0
    for bid in range(grid_x):
        for tid in range(block_x):
            threads_run += 1
            regs: Dict[int, int] = {}
            preds: Dict[int, bool] = {}
            carry: Optional[int] = None
            pc = 8
            steps = 0
            while True:
                while pc % 64 == 0 and pc not in insts:
                    pc += 8
                if pc not in insts or steps > 500:
                    first_err = first_err or f"runaway pc={pc:#x}"
                    break
                steps += 1
                ins = insts[pc]
                pc += 8
                if ins.pred is not None:
                    if ins.pred not in preds:
                        first_err = first_err or f"read unset P{ins.pred}"
                        break
                    cond = preds[ins.pred]
                    if ins.pred_neg:
                        cond = not cond
                    if not cond:
                        continue
                op = ins.op
                if op == "EXIT":
                    break
                if op == "NOP":
                    continue
                if op == "MOV_C":
                    rd, c_off = ins.args
                    regs[rd] = cb[c_off]  # type: ignore[index]
                elif op == "S2R":
                    rd, sr = ins.args
                    regs[rd] = bid if sr == "SR_CTAID.X" else tid  # type: ignore[index]
                elif op == "MOV32I":
                    rd, imm32 = ins.args
                    regs[rd] = imm32  # type: ignore[index]
                elif op == "IMAD_IMM":
                    rd, ra, imm19, rc = ins.args
                    regs[rd] = ((regs[ra] * imm19) + regs[rc]) & M32  # type: ignore[index,operator]
                elif op == "ISETP_GE_U32":
                    pd, ra, imm19 = ins.args
                    preds[pd] = regs[ra] >= imm19  # type: ignore[index,operator]
                elif op == "ISCADD_CC_4":
                    rd, ra, c_off = ins.args
                    full = ((regs[ra] << 4) & M32) + cb[c_off]  # type: ignore[index,operator]
                    regs[rd] = full & M32  # type: ignore[index]
                    carry = (full >> 32) & 1
                elif op == "IMAD_U32_HI_X":
                    rd, ra, rc, c_off = ins.args
                    assert carry is not None
                    hi_prod = (regs[ra] * regs[rc]) >> 32  # type: ignore[index,operator]
                    regs[rd] = (hi_prod + cb[c_off] + carry) & M32  # type: ignore[index,operator]
                elif op == "LD_E_128":
                    rd, ra, imm24 = ins.args
                    assert rd % 4 == 0 and ra % 2 == 0  # type: ignore[operator]
                    addr = ((regs[ra] | (regs[ra + 1] << 32)) + imm24) & M64  # type: ignore[index,operator]
                    vals = load128(addr)
                    for k in range(4):
                        regs[rd + k] = vals[k]  # type: ignore[index,operator]
                elif op == "ST_E_128":
                    ra, imm24, rd = ins.args
                    assert rd % 4 == 0 and ra % 2 == 0  # type: ignore[operator]
                    addr = ((regs[ra] | (regs[ra + 1] << 32)) + imm24) & M64  # type: ignore[index,operator]
                    vals = (regs[rd], regs[rd + 1], regs[rd + 2], regs[rd + 3])  # type: ignore[index,operator]
                    store128(addr, vals, bid)
                elif op == "FADD":
                    rd, ra, rb = ins.args
                    use_ftz = ins.ftz if force_ftz is None else force_ftz
                    regs[rd] = f32_add_bits(regs[ra], regs[rb], rounding=rounding, ftz=use_ftz)  # type: ignore[index]
                else:
                    first_err = first_err or f"unhandled op {op}"
                    break
            if regs:
                max_reg = max(max_reg, max(regs))
            if regs.get(1) != cb[0x44]:
                r1_all_ok = False
                first_err = first_err or f"R1 not preserved on thread ({bid},{tid})"

    part_guard_ok = (bytes(part_buf[:GUARD_BYTES]) == part_guard) and (bytes(part_buf[-GUARD_BYTES:]) == part_guard)
    out_guard_ok = (bytes(out_buf[:GUARD_BYTES]) == out_guard) and (bytes(out_buf[-GUARD_BYTES:]) == out_guard)
    part_intact = bytes(part_buf[GUARD_BYTES:-GUARD_BYTES]) == part_bytes
    out_data = bytes(out_buf[GUARD_BYTES:-GUARD_BYTES])
    last_writes = sum(1 for b in stores.values() if b == grid_x - 1)
    ok = (
        first_err is None
        and part_guard_ok
        and out_guard_ok
        and part_intact
        and oob_loads == 0
        and oob_stores == 0
        and duplicate_stores == 0
        and r1_all_ok
    )
    return ExecReport(
        ok=ok,
        output=out_data,
        error=first_err,
        threads_run=threads_run,
        vectors_written=len(stores),
        last_block_writes=last_writes,
        max_reg=max_reg,
        part_guard_ok=part_guard_ok,
        out_guard_ok=out_guard_ok,
        part_intact=part_intact,
        oob_loads=oob_loads,
        oob_stores=oob_stores,
        duplicate_stores=duplicate_stores,
        r1_preserved_all_threads=r1_all_ok,
    )


def exact_oracle_reduce(
    part_bytes: bytes,
    fours: int,
    panels: int,
    *,
    rounding: str = "RN",
    ftz: bool = False,
    order: str = "forward",
    split_point: Optional[int] = None,
    swap_adj: Optional[int] = None,
) -> bytes:
    """Independent exact Decimal IEEE-754 panel-sum oracle (supports Inf/overflow/FTZ/mutants)."""
    stride = fours * 16
    assert len(part_bytes) == panels * stride
    out = bytearray(stride)
    for i in range(fours):
        res_lanes: List[int] = []
        for c in range(4):
            seq = [U32.unpack_from(part_bytes, (k * fours + i) * 16 + c * 4)[0] for k in range(panels)]
            if swap_adj is not None:
                seq[swap_adj], seq[swap_adj + 1] = seq[swap_adj + 1], seq[swap_adj]
            if order == "forward":
                acc = seq[0]
                for v in seq[1:]:
                    acc = f32_add_bits(acc, v, rounding=rounding, ftz=ftz)
            elif order == "reverse":
                acc = seq[-1]
                for v in reversed(seq[:-1]):
                    acc = f32_add_bits(acc, v, rounding=rounding, ftz=ftz)
            elif order == "pairwise":
                cur = list(seq)
                while len(cur) > 1:
                    cur = [f32_add_bits(cur[j], cur[j + 1], rounding=rounding, ftz=ftz) for j in range(0, len(cur), 2)]
                acc = cur[0]
            elif order == "split":
                assert split_point is not None
                al = seq[0]
                for v in seq[1:split_point]:
                    al = f32_add_bits(al, v, rounding=rounding, ftz=ftz)
                ar = seq[split_point]
                for v in seq[split_point + 1 :]:
                    ar = f32_add_bits(ar, v, rounding=rounding, ftz=ftz)
                acc = f32_add_bits(al, ar, rounding=rounding, ftz=ftz)
            else:
                raise ValueError(order)
            res_lanes.append(acc)
        struct.pack_into("<4I", out, i * 16, *res_lanes)
    return bytes(out)


# =============================================================================
# 3. BRAND-NEW INDEPENDENT ADVERSARIAL CORPUS
# =============================================================================

def make_adversarial_corpus(panels: int, fours: int) -> Tuple[bytes, Dict[str, int]]:
    """Build an adversarial panel-major [panels, fours, 4] uint32 corpus covering:
      - subnormal + subnormal -> subnormal (pos/neg)
      - subnormal + subnormal -> normal carry (0x00400000 + 0x00400000 = 0x00800000)
      - normal + normal -> subnormal underflow (0x00800005 + 0x80800001 = 0x00000004)
        and negative (0x00800001 + 0x80800005 = 0x80000004) -- UNTESTED by check.py!
      - normal -> subnormal -> normal multi-panel recovery (for 8-panel)
      - finite overflow to +Inf and -Inf (crashes check.py & validation/panels.py!)
      - overflow associativity trap: (+FLT_MAX + +FLT_MAX) + (-FLT_MAX) = +Inf vs FLT_MAX
      - signed zero preservation (-0.0 vs +0.0) & FTZ-flushed -subnormal + -0.0
      - exact RN ties-to-even (distinguishes RN from RZ, RU, RD, RNA)
      - all split boundaries s=1..6 and adjacent swaps 1..6 (present inside 77-tail!)
    """
    assert panels in (2, 8)
    buf = bytearray(panels * fours * 16)
    counts: Dict[str, int] = {}

    def put_vec(i: int, cols: Sequence[Sequence[int]]) -> None:
        assert len(cols) == 4 and all(len(c) == panels for c in cols)
        for k in range(panels):
            struct.pack_into("<4I", buf, (k * fours + i) * 16, cols[0][k], cols[1][k], cols[2][k], cols[3][k])

    PZERO = 0x00000000
    NZERO = 0x80000000
    FLT_MAX = 0x7F7FFFFF
    NFLT_MAX = 0xFF7FFFFF
    B = pack_f32_bits(16777216.0)      # 2^24
    NB = pack_f32_bits(-16777216.0)
    ONE = pack_f32_bits(1.0)
    NONE = pack_f32_bits(-1.0)
    T1 = pack_f32_bits(16777218.0)     # odd mantissa near 2^24
    NT1 = pack_f32_bits(-16777218.0)

    def pad8(prefix: List[int], fill: int = PZERO) -> List[int]:
        return prefix + [fill] * (panels - len(prefix))

    for i in range(fours):
        mode = i % 16
        counts[f"mode_{mode}"] = counts.get(f"mode_{mode}", 0) + 1
        fp = pack_f32_bits(float(i + 1) * 4.0 + 0.125)
        if panels == 2:
            if mode == 0:
                # Subnormal + subnormal -> subnormal (pos & neg) & subnormal -> normal carry!
                cols = [
                    [0x00000003, 0x00000005],           # +sub + +sub -> +sub (0x8)
                    [0x80000003, 0x80000005],           # -sub + -sub -> -sub (0x80000008)
                    [0x00400000, 0x00400000],           # 2^-127 + 2^-127 = 2^-126 NORMAL!
                    [0x80400001, 0x80400001],           # -sub + -sub -> -normal!
                ]
            elif mode == 1:
                # NORMAL + NORMAL -> SUBNORMAL underflow (catches output-only FTZ!)
                cols = [
                    [0x00800005, 0x80800001],           # +4*2^-149 subnormal (FTZ -> +0.0)
                    [0x00800001, 0x80800005],           # -4*2^-149 subnormal (FTZ -> -0.0)
                    [0x00800001, 0x80800000],           # +1*2^-149 min subnormal
                    [0x00800000, 0x80800001],           # -1*2^-149 min neg subnormal
                ]
            elif mode == 2:
                # Finite overflow to +Inf and -Inf (crashes struct.pack("<f", ...))
                cols = [
                    [FLT_MAX, FLT_MAX],                 # -> +Inf
                    [NFLT_MAX, NFLT_MAX],               # -> -Inf
                    [FLT_MAX, 0x73800000],              # FLT_MAX + 2^104 -> +Inf (tie-to-even over)
                    [fp, pack_f32_bits(0.5)],
                ]
            elif mode == 3:
                # RN ties-to-even (distinguishes RN from RZ, RU, RD, RNA)
                cols = [
                    [B, ONE],                           # RN/RZ/RD -> 2^24; RU/RNA -> 2^24+2
                    [T1, ONE],                          # RN/RU/RNA -> 2^24+4; RZ/RD -> 2^24+2
                    [NT1, NONE],                        # RN/RD/RNA -> -(2^24+4); RZ/RU -> -(2^24+2)
                    [NB, NONE],                         # RN/RZ/RU -> -2^24; RD/RNA -> -(2^24+2)
                ]
            elif mode == 4:
                # Signed zeros + FTZ sign preservation
                cols = [
                    [NZERO, NZERO],                     # -0.0
                    [NZERO, PZERO],                     # +0.0
                    [0x80000001, NZERO],                # -sub + -0.0 -> -sub (FTZ -> -0.0)
                    [0x00800000, 0x80800000],           # +2^-126 + -2^-126 -> +0.0
                ]
            else:
                cols = [
                    [pack_f32_bits(((i * 7 + c * 13) % 251 - 125) / 8.0 + i * 0.25),
                     pack_f32_bits(((i * 11 + c * 5) % 199 - 99) / 16.0 + 0.03125)]
                    for c in range(4)
                ]
        else:
            # 8 panels: repeats every 16 vectors => 4.8x inside the 77-vector tail [768..844]!
            if mode == 0:
                # Subnormal inputs + carry to normal + multi-panel recovery
                cols = [
                    pad8([0x00000003, 0x00000005]),                      # +sub + +sub -> +sub
                    pad8([0x00400000, 0x00400000]),                      # +sub + +sub -> +normal
                    pad8([0x00800003, 0x80800000, 0x00800000]),          # norm->sub->norm recovery!
                    pad8([0x80800003, 0x00800000, 0x80800000]),          # neg norm->sub->norm recovery!
                ]
            elif mode == 1:
                # Normal + normal -> subnormal underflow (both signs, in late panels too!)
                cols = [
                    pad8([0x00800005, 0x80800001]),
                    pad8([0x00800001, 0x80800005]),
                    [PZERO, PZERO, PZERO, PZERO, PZERO, PZERO, 0x00800005, 0x80800001],
                    [PZERO, PZERO, PZERO, PZERO, PZERO, PZERO, 0x00800001, 0x80800005],
                ]
            elif mode == 2:
                # Finite overflow to +-Inf AND overflow reassociation trap!
                cols = [
                    pad8([FLT_MAX, FLT_MAX, NFLT_MAX]),                  # (+Inf) + (-FLT_MAX) = +Inf (reassoc -> FLT_MAX!)
                    pad8([NFLT_MAX, NFLT_MAX, FLT_MAX]),                 # (-Inf) + (+FLT_MAX) = -Inf (reassoc -> -FLT_MAX!)
                    [PZERO, PZERO, PZERO, FLT_MAX, FLT_MAX, NFLT_MAX, PZERO, fp],  # 4+4 split trap via overflow!
                    pad8([fp, pack_f32_bits(0.25)]),
                ]
            elif mode == 3:
                # RN ties-to-even distinguishing RN vs RZ, RU, RD, RNA
                cols = [
                    pad8([B, ONE]),
                    pad8([T1, ONE]),
                    pad8([NT1, NONE]),
                    pad8([NB, NONE]),
                ]
            elif mode == 4:
                # Signed zeros + FTZ sign preservation
                cols = [
                    [NZERO] * 8,
                    [NZERO, PZERO, NZERO, NZERO, NZERO, NZERO, NZERO, NZERO],
                    [0x80000001, NZERO, NZERO, NZERO, NZERO, NZERO, NZERO, NZERO],
                    [0x00800001, 0x80800005, NZERO, NZERO, NZERO, NZERO, NZERO, NZERO],
                ]
            elif 5 <= mode <= 10:
                # Explicit split s=(mode-4) in 1..6 and adjacent swaps
                s_idx = mode - 5  # 0..5
                if s_idx <= 3:
                    seq = [PZERO] * s_idx + [B, ONE, ONE, NB] + [PZERO] * (4 - s_idx)
                    seq[7] = fp if s_idx < 3 else seq[7]
                elif s_idx == 4:
                    seq = [PZERO, PZERO, PZERO, PZERO, B, ONE, ONE, NB]
                else:
                    seq = [PZERO, PZERO, PZERO, PZERO, B, ONE, NB, NONE]
                cols = [seq, seq, seq, [fp, PZERO, PZERO, PZERO, PZERO, PZERO, PZERO, pack_f32_bits(0.125 * (s_idx + 1))]]
            elif mode == 11:
                # Adjacent swap 6<->7 + pairwise + reverse traps
                cols = [
                    [PZERO, PZERO, PZERO, PZERO, PZERO, B, ONE, NB],
                    [B, ONE, NB, NONE, PZERO, PZERO, PZERO, fp],
                    [ONE, B, NB, PZERO, PZERO, PZERO, PZERO, fp],
                    [fp, pack_f32_bits(0.0625), pack_f32_bits(0.0625), pack_f32_bits(0.125),
                     pack_f32_bits(0.125), pack_f32_bits(0.0625), pack_f32_bits(0.0625), pack_f32_bits(0.125)],
                ]
            else:
                cols = [
                    [pack_f32_bits((((i * 7 + c * 13 + k * 29) % 251) - 125) / 16.0 + (float(i + 1) if k == (i + c) % 8 else 0.03125))
                     for k in range(8)]
                    for c in range(4)
                ]
        put_vec(i, cols)
    return bytes(buf), counts


# =============================================================================
# 4. MAIN INDEPENDENT AUDIT HARNESS
# =============================================================================
