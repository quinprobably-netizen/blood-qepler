# The Tesla K80 (GK210, `sm_37`)

What we have learned about the Tesla K80 from NVIDIA's guides, Mesa, envytools, disassembled listings, and runs on a real card. Each claim is marked by how sure we are:

- **Measured on the card**: observed directly on a GK210 die running Linux driver `470.256.02`.
- **Counted**: derived by our own programs from machine words, headers, or simulator traces.
- **Read in a listing**: seen in `ptxas` 11.4.152 / `cuobjdump` output or reproduced byte for byte against `ptxas`.
- **From a document**: taken from NVIDIA's GK110/210 whitepaper, Kepler Tuning Guide v11.4, CUDA 11.4 headers, Mesa 22.3.6, Linux 7.4-rc7 `nouveau`, or NVIDIA's `open-gpu-doc` headers.
- **Guess / Open**: not confirmed by silicon or an authoritative source.

Numbers starting with `0x` are hexadecimal. Bit positions count from bit 0 (least significant).

---

## Glossary

| Term | Meaning |
|---|---|
| **Die** | One GK210 GPU chip with its own 12 GiB memory; a Tesla K80 board holds two dies behind one PCIe switch |
| **SMX** | Streaming Multiprocessor; one compute unit on a die (13 per K80 die) holding cores, registers, shared memory, and warp schedulers |
| **Warp** | 32 threads that execute in lockstep as the hardware scheduling unit |
| **Block (CTA)** | A Cooperative Thread Array of 1 to 1,024 threads (up to 32 warps) that run on one SMX and share memory and barriers |
| **Guard (predicate)** | A 4-bit condition (`P0..P6`, `PT` = always, plus invert) on an instruction deciding which lanes of a warp execute it |
| **Issue slot** | One instruction dispatch by a warp scheduler; two dual-issued instructions use one slot |
| **Control word** | A 64-bit word before every 7 instructions telling Kepler how many cycles to wait after each instruction (or whether to pair it) |
| **Dual issue** | Dispatching two independent instructions from the same warp in one clock (`0x04` control byte) |
| **Paper cycles** | Sum of control-word wait fields along one lane's path; ignores memory misses, barriers, and other warps, so it is not run time |
| **Cubin** | 64-bit ELF binary holding Kepler machine code (`SASS`), metadata (`.nv.info`), and constant/shared layouts for `libcuda` |
| **PTX / SASS** | PTX is NVIDIA's virtual GPU assembly; SASS is the real 64-bit GK210 machine code emitted by `ptxas` or our compiler |
| **QMD** | Queue Meta Data: the 256-byte launch descriptor the hardware reads to start a kernel grid |
| **LDG** | Global load instruction routed through the 48 KB read-only (texture) cache using a plain 64-bit pointer |
| **TEXDEPBAR** | Wait instruction that stalls a warp until at most `n` outstanding `LDG` loads remain in flight |
| **Barrier** | `BAR.SYNC`: a block-wide synchronization point that every warp in the block must reach (or the block deadlocks) |
| **L2 / read-only cache** | L2 is the 1.5 MiB cache shared across all SMXs on a die; the read-only cache is 48 KB per SMX and incoherent with writes |
| **SECDED ECC** | Single-Error Correct, Double-Error Detect memory protection enabled across registers, caches, and GDDR5 |
| **`libcuda`** | NVIDIA's user-space Driver API library (`libcuda.so.1`, branch 470) that submits cubins to the closed kernel driver |

---

## Hardware at a glance

A Tesla K80 holds two independent GK210 (`sm_37`) dies on one board, joined by an on-board PCIe 3.0 switch. Each die appears as a separate CUDA device with its own 12 GiB GDDR5 memory (from a document: Kepler Tuning Guide v11.4, p. 8).

| Property | GK210 (`sm_37`) | Source |
|---|---|---|
| Multiprocessors (SMX) per die | 13 enabled on K80 (15 on full die) | From a document (whitepaper p. 6; K80 count 13 also checked in occupancy estimates) |
| Execution units per SMX | 192 SP, 64 DP (1/3 SP rate), 32 SFU, 32 LD/ST, 16 TEX | From a document (whitepaper p. 6, 8, 12) |
| Warp schedulers per SMX | 4 schedulers, 2 dispatch units each (up to 2 independent instructions per warp per clock) | From a document (whitepaper p. 9) |
| Threads per warp / per block | 32 / 1,024 | From a document (whitepaper p. 7; measured block max 1,024 at 42 and 52 regs on die 0) |
| Max warps / blocks per SMX | 64 warps (2,048 threads) / 16 blocks | From a document (whitepaper p. 7) |
| 32-bit registers per SMX | 131,072 (512 KiB, 2× GK110) | From a document (whitepaper p. 7, 11) |
| Max registers per thread block | **65,536** (distinct from per-SMX 131,072) | **Measured on the card** (driver 470.256.02 attribute 12; whitepaper p. 7) |
| Max registers per thread | 255 (register 255 is `RZ`) | From a document (whitepaper p. 7) & read in a listing |
| Configurable on-chip memory per SMX | 128 KB total: 112/16, 96/32, or 80/48 KB (shared / L1) | From a document (whitepaper p. 13; Tuning Guide p. 5) |
| Max shared memory per block | 48 KB (49,152 bytes) | From a document (whitepaper p. 7; Tuning Guide p. 5) |
| Read-only data cache per SMX | 48 KB (separate texture pipe, incoherent with writes) | From a document (whitepaper p. 14; Tuning Guide p. 6) |
| L2 cache per die | 1,536 KB (1.5 MiB), unified across all SMXs | From a document (whitepaper p. 14) |
| Memory protection | SECDED ECC on registers, shared, L1, L2, DRAM; parity-invalidate on read-only cache | From a document (whitepaper p. 14) |
| Measured clocks (P0, base) | 562 MHz core, 2,505 MHz memory | **Measured on the card** (driver 470.256.02, AutoBoost off) |
| Other clock states | Idle P8 324 MHz; GPU Boost up to 875 MHz | From a document / driver tables (Tuning Guide p. 7) |

L1 caches local memory (spills and stack) by default; global loads go through L2 or the read-only cache unless opted into L1 via `-Xptxas -dlcm=ca` (from a document: Tuning Guide p. 6).

---

## The image (cubin ELF)

*Read in a listing (reproduced byte for byte against `ptxas` 11.4.152 for pointwise, exchange, Q8 sum, and global-array kernels). Two Q8 sum images written solely by our Blood compiler (plus four pointwise images matching `ptxas` and the CUDA version of the sum, which uses `LDG`) were loaded and run by driver `470.256.02` on a GK210 die (**measured on the card** in Sessions 2–5).*

A cubin is a 64-bit little-endian ELF file.

| Header field | Value |
|---|---|
| OS ABI, ABI version | `0x33`, 7 |
| Type, machine, version | 2 (`ET_EXEC`), `0xbe` (190), `0x72` (114, toolkit 11.4) |
| Flags (`e_flags`) | `0x250525` (`0x25` = 37 in two bytes; meaning of the remaining bits is open) |

A single-kernel image called `NAME` without shared memory has these sections in order:

| Section | Type / Flags | Holds |
|---|---|---|
| `.shstrtab`, `.strtab`, `.symtab` | standard | String tables also list `.symtab_shndx` and `.nv.shared.NAME` even when absent |
| `.nv.info` | `0x70000000` | Per-symbol register count, stack size, and frame size |
| `.nv.info.NAME` | `0x70000000` | Parameters, max registers, instruction offset lists, thread limits |
| `.nv.rel.action` | `0x7000000b` | Fixed 216-byte relocation table (words 0, 1, and 26 have unknown meaning) |
| `.nv.constant0.NAME` | `SHT_PROGBITS` (1), `ALLOC` (2) | Zeros: `0x140` header bytes plus parameter area |
| `.text.NAME` | `SHT_PROGBITS` (1), `ALLOC\|EXEC` (6), align 64 | Machine code. Top byte of `sh_info` = register count; low 24 bits = symbol index |

There are three program headers: one for the header table, one covering constant bank and code (`PT_LOAD` RX), and one empty (or `PT_LOAD` RW for shared/global data). GNU `readelf` warns on NVIDIA's own cubins as well.

### Shared memory, barriers, and relocations in cubins

*Read in a listing. Probe cubins of our own with shared memory and barriers, which aren't in this tree, were loaded and ran in Sessions 7 and 7b (**measured on the card**). No cubin of ours with relocations has been loaded by a real driver.*

- **Shared memory:** Adds `.nv.shared.NAME` (`SHT_NOBITS` = 8, `SHF_WRITE|SHF_ALLOC` = 3, `sh_offset = e_shoff`, `sh_info` = `.text` section index, `sh_addralign` = widest access in bytes, e.g. 4 or 8). `PT_LOAD[2]` gets `PF_R|PF_W` (6), `p_filesz = 0`, `p_memsz = shared_size`.
- **Barriers:** Encoded in `.text.NAME` `sh_flags` starting at bit 20 (`SHF_BARRIERS`: `0x00100006` for 1 barrier, `0x00200006` for 2).
- **Relocations for a global array:** Two `REL` record types against a symbol in `.nv.global.init`, each targeting a `MOV32I` whose immediate (bits 23..54) is 0 in the file (reproduced across 1,168 inputs against `ptxas` 11.4.3; driver load resolution is not yet measured on a card):
  - `0xd` (`R_CUDA_ABS32_LO_23`): writes address bits 0..31 into the immediate.
  - `0xe` (`R_CUDA_ABS32_HI_23`): writes address bits 32..63 into the immediate.

### Metadata records (`.nv.info` and `.nv.info.NAME`)

A record starts with a format byte and a tag byte. Format `0x04` is followed by a 16-bit length and that many payload bytes. Format `0x03` carries a 16-bit value inline.

| Tag | `cuobjdump` name | Meaning / observed value |
|---|---|---|
| `0x2f` | `REGCOUNT` | Symbol index + 32-bit register count (in `.nv.info`) |
| `0x23`, `0x12`, `0x11` | `MAX_STACK_SIZE`, `MIN_STACK_SIZE`, `FRAME_SIZE` | Symbol index + size in bytes (0 when no stack/spills) |
| `0x37` | `CUDA_API_VERSION` | `0x72` (114) |
| `0x0a` | `PARAM_CBANK` | Constant bank 0 symbol index, offset `0x140`, parameter byte size |
| `0x19` | `CBANK_PARAM_SIZE` | Parameter byte size (format 3) |
| `0x17` | `KPARAM_INFO` | One per parameter, last first: index 0, ordinal, offset, size |
| `0x1b` | `MAXREG_COUNT` | Max registers allowed (e.g. `255`, or `0x60` under `.minnctapersm`) |
| `0x05` | `MAX_THREADS` | Declared `[x, y, z]` block limit when `.maxntid` is set |
| `0x1c` | `EXIT_INSTR_OFFSETS` | Byte offsets of all `EXIT` instructions |
| `0x1d` | `S2RCTAID_INSTR_OFFSETS` | Byte offsets of `S2R SR_CTAID.*` instructions |
| `0x1e` | `CRS_STACK_SIZE` | `0x210` when a branch can diverge lanes inside a warp (absent otherwise) |
| `0x25` | `LD_CACHEMOD_INSTR_OFFSETS` | Byte offsets of `LDG` instructions (the only extra record needed by `LDG` kernels) |
| `0x28` | `COOP_GROUP_INSTR_OFFSETS` / shuffles | Byte offsets of `SHFL` instructions |

An entry named `_param` collides with the string table's own `_param` suffix, altering the layout; our writer refuses it. Driver `470.256.02` ignores unreferenced trailing strings appended to `.strtab` (**measured on the card** in Sessions 4 and 5).

---

## Constant bank 0

*Read in a listing; parameter layout confirmed on the card in Sessions 2–5.*

| Offset | Holds |
|---|---|
| `0x44` | Stack top. Compiled code copies it into `R1` first, even when no stack is used |
| `0x140` | Kernel parameters, each aligned to its own size, up to 4,096 bytes total (checked with `ptxas`; limit from CUDA docs) |

Pointers take 8 bytes and `f32`/`i32` take 4 bytes. For `(q*, float, x*, out*)` the offsets are `0, 8, 16, 24`, with 4 bytes of padding after the float.

---

## Instruction words

*Read in a listing (reproduced for all forms in our compiler; verified across 80 listings, 154 kernels, 54,682 instructions).*

Each instruction is 64 bits. Across the forms we emit, operand fields stay in fixed positions:

| Bits | Field |
|---|---|
| 2..9 | Destination register (`Rd`), or stored value on stores |
| 10..17 | First operand (`Ra`) |
| 18..21 | Guard predicate: 3 bits predicate index (`P0..P6`, `7` = `PT` always), bit 21 = invert |
| 23.. | Second operand: register (8 bits), constant bank word offset (14 bits), or immediate |
| 42..49 | Third operand (`Rc`), or predicate input on `ISETP`/`SEL` (bits 42..45) |

- Register `255` (`RZ`) reads as zero and discards writes.
- A 64-bit address uses an even register and the next one (`R2n`, `R2n+1`).
- 128-bit loads and stores (`LD.E.128`, `ST.E.128`, `LDG.E.128`) use four consecutive registers starting at a multiple of 4.
- `LD.E.64` (8-byte non-texture global load) never appeared in any archived listing we inspected; 8-byte global loads appear as `LDG.E.64.{P,T}` instead.

Sample fixed bits (all operands zero, guard `PT`):

| Instruction | 64-bit word |
|---|---|
| `MOV Rd, c[0x0][..]` | `64c03c00001c0002` |
| `S2R Rd, SR_TID.X` | `86400000109c0002` |
| `S2R Rd, SR_CTAID.X` | `86400000129c0002` |
| `IADD Rd.CC, Ra, c[0x0][..]` | `60840000001c0002` |
| `IADD.X Rd, Ra, c[0x0][..]` | `60804000001c0002` |
| `ISCADD Rd.CC, Ra, c[0x0][..], 0x2` | `60c40800001c0002` |
| `LD.E Rd, [Ra]` | `c4800000001c0000` |
| `LD.E.128 Rd, [Ra]` | `c6800000001c0000` |
| `LD.E.S8 Rd, [Ra]` | `c1800000001c0000` |
| `ST.E [Ra], Rd` | `e4800000001c0000` |
| `LDS Rd, [Ra]` | `7a600000001c0002` |
| `STS [Ra], Rd` | `7ae00000001c0002` |
| `FMUL Rd, Ra, Rb` | `e3400000001c0002` |
| `FADD Rd, Ra, Rb` | `e2c00000001c0002` |
| `I2F.F32.S16 Rd, Rb` | `e5c00000001c9802` |
| `BAR.SYNC 0x0` | `8540dc00001c0002` |
| `EXIT` | `18000000001c003c` |

The full encoding table with allowed operands is in [encode.blood](../../experiments/compiler/encode.blood), and the larger table with branches and texture loads is in [isa.blood](../../experiments/controlflow/isa.blood).

After the last instruction (either an unconditional `EXIT` or an unconditional backward `BRA`), a cubin ends with a self-branch (`BRA` to itself) followed by `NOP`s up to the next 64-byte boundary. If the last instruction is the seventh instruction of its 64-byte group, the self-branch sits where the next control word would normally go, so the final group has no control word.

---

## Control words and dual-issue pairs

*Positions read in a listing and reproduced. Meanings from a document (whitepaper p. 10, Mesa 22.3.6, envytools). Two kernels scheduled by our rules gave bit-exact outputs on GK210 (**measured on the card**), which does not prove any single wait number.*

Kepler removes hardware math-pipeline scoreboarding to save power and puts deterministic math-latency waits directly in the instruction stream (from a document: whitepaper p. 10). Hardware still scoreboards long, variable-latency operations (loads and texture fetches).

Every 64-byte group starts with one 64-bit control word followed by seven 64-bit instructions:

```text
bits 63..58   000010
bits 57..2    seven 8-bit scheduling fields (lowest field = first instruction)
bits  1..0    00
```

Instruction `n` (0-indexed) sits at byte offset `8 × (n + floor(n / 7) + 1)`.

| Field byte | Meaning | Source |
|---|---|---|
| `0x20`..`0x3f` | Stall 1..32 cycles before issuing the next instruction (`0x20 + cycles - 1`) | From a document (Mesa `gk110:2492-2506`, `nvc0:3198-3224`) |
| `0x04` | Dual-issue: dispatch together with the next instruction | From a document (Mesa `nvc0:3204`) & read in a listing |
| `0x00` | Used on `BRA`, `NOP`, and reconvergent instructions (also seen in a few other spots) | Read in a listing |
| `0xc2`, `0x92`, `0xa2` | Used on `TEXDEPBAR` (Mesa emits `0xc2` only, decoded as 5 cycles by Mesa's `getCycles`) | From a document & read in a listing |

### Dual-issue pairs

Each SMX has four warp schedulers with two dispatch units each (whitepaper p. 9). Across 80 archived listings (154 kernels, 54,682 instructions), NVIDIA paired instructions **12,562 times** (counted). In the kernels we compared on our scoreboard, NVIDIA dual-issues **19% to 29%** of its instructions, while the schedules that our compiler works out itself never pair (`>= 1` cycle everywhere). The 14 sequences that it finishes carry `ptxas`'s control words, pairs included (counted). On a full SMX where 4 schedulers bound issue rate to `slots / 4` cycles per block, missing pairs are our largest issue-slot gap: on the kernels where we exceed NVIDIA's slot count, we use **1.10× to 1.19×** as many slots (`1.10×`–`1.19×` on fused Q8, `1.15×` on 64-panel Q8 sum; on small Q8 sums we use `1.00×` at 1 panel and `0.93×` at 8 panels, all counted). Common pairs seen in listings include `FFMA+LDS`, `FFMA+FFMA`, `FFMA+SHFL`, `SHFL+FADD`, and `BFE+SHFL`. One class is confirmed on silicon so far:

- **`FMUL+FMUL` goes out together (measured on the card, Session 7b).** With 64 warps per SMX, a loop with its `FMUL` pairs marked `0x04` took 146.5 µs against 173.0 µs for the same instructions unpaired: 26.6 µs less (99 % CI 25.9..28.1), **81 %** of the 32.8 µs that perfect pairing would save. All 106,496 numbers were right.
- **`FMUL+I2F.F32.S8` gives the right numbers** (all 106,496, measured on the card), but whether the two go out together stays open: the conversions themselves slowed the loop (see below).
- **Every other class is open**, `FFMA+FFMA` and `FFMA+LDS` included. A `0x04` in NVIDIA's listing shows that the pair is allowed, not that it saves a slot.

### What an instruction costs in slots

One issue slot is one cycle of one scheduler, so with all four busy an SMX spends 0.25 cycles on it.

| Instruction | Cost | Mark |
|---|---|---|
| `LDS.128`, 4-byte banks | **2 slots** (2.14; 99 % CI 2.10..2.19) | Measured on the card (Session 7b) |
| `LDS.128`, 8-byte banks | **2 slots** (2.14; 2.06..2.16) | Measured on the card (Session 7b) |
| `LDS.64`, 4-byte banks | **1 slot** (1.07; 1.03..1.10) | Measured on the card (Session 7b) |
| `FFMA` that reads two registers of one bank | **+0.23 cycles of an SMX**, about 0.9 slot | Measured on the card (Session 7b), if the banks lie as below |
| `I2F.F32.S8` | At most about **1.35 to 1.44 cycles of an SMX** for one warp | Guess (our estimate from two measured times) |

- **Wide shared loads save no slots.** One `LDS.128` costs as many as two `LDS.64` for the same 16 bytes. It still saves an instruction and its place in the code.
- **The converter from bytes is slower than its slots.** A loop of unpaired `FMUL` and `I2F.F32.S8` took **215.3 µs** where its slots need 146.7 µs (measured on the card; slots counted). Paired, it took 202.9 µs. The twin loop with a second `FMUL` in place of each conversion has the same slots and took 173.0 µs, 26.3 µs over them. Taking those 26.3 µs off both times and dividing by the 73,728 conversions of an SMX gives 1.44 and 1.35 cycles each. That is an estimate, not a measurement of the converter: it assumes that both loops lose the same time to everything else.

### Register banks

Registers lie in **four banks**. Register `n` lies in the bank given by `n % 8`:

| Bank | `n % 8` | Registers |
|---|---|---|
| 1 | 0, 2 | `R0 R2 R8 R10 R16 R18` … |
| 2 | 1, 3 | `R1 R3 R9 R11 R17 R19` … |
| 3 | 4, 6 | `R4 R6 R12 R14 R20 R22` … |
| 4 | 5, 7 | `R5 R7 R13 R15 R21 R23` … |

- **The layout isn't NVIDIA's word.** We know of no NVIDIA document that gives it. Junjie Lai and André Seznec published the same four banks for the GTX 680 (GK104), as a guess from their measurements (*Performance Upper Bound Analysis and Optimization of SGEMM on Fermi and Kepler GPUs*, CGO 2013, [hal-00789958](https://inria.hal.science/hal-00789958), from a document). They saw `FFMA` throughput halve when two different sources lie in one bank. We tried all 105 ways to pair the eight remainders on 84 listings: NVIDIA's allocator breaks this one in 1.3 % of 187,411 instructions and the next best in 13.1 % (counted). That is a second way to the same four banks.
- **The cost is measured.** Two loops that differ only in the number of one source register took 933.6 µs with both factors of each `FFMA` in one bank and 773.4 µs with all three sources in different banks, so **+0.23 cycles of an SMX per `FFMA`** (99 % CI +0.23..+0.23, Session 7b). This is the cost of a second register of one bank only if the layout is right.
- **What it doesn't show:** with 16 warps per scheduler, a delay that holds only the warp itself stays hidden. Whether two instructions that go out together share their reads is open too.
- **Do this:** give the sources of one instruction different banks, first in inner loops. `FFMA R20, R0, R2, R20` reads twice from bank 1, `FFMA R20, R0, R1, R20` doesn't.

---

## Waits by kind and where each number comes from

The scheduler is outside this release. Two inputs to its decisions can be described here.

1. **Mesa 22.3.6 rules** (from a document: `nv50_ir_target_nvc0.cpp` and `nv50_ir_emit_nvc0.cpp`):
   - Standard ALU, shift, logic, compare, convert, move, float multiply, and store-to-load (same space): **9 cycles** (`latency:594`). *(An earlier note misattributed our 24-cycle store-to-load rule to Mesa; Mesa itself uses 9.)*
   - Global or shared load to first use: **24 cycles** (`latency:583-588`).
   - Predicate or carry flag (`CC`) result: **+4 cycles** on top of register latency (`nvc0:3479, 3482`).
   - Same-space load-to-load or store-to-store: **4 cycles** (`nvc0:3384, 3388`).
   - Same-space load-to-store: **24 cycles** (`nvc0:3385`).
   - After `EXIT`: **15 cycles** (`nvc0:3187`).
2. **Our conservative extensions** (guess / safety margin):
   - `IMAD`: 15 cycles (4 apart), matching Mesa's `MUL` rather than its 9-cycle `IMAD`.
   - `S2R`, `SHFL`, and store-to-load: 24 cycles.
   - Overwrite (WAR/WAW) of a register: wait at least the earlier writer's full read latency (Mesa notes WAR/WAW "don't seem to matter").
   - After `BAR.SYNC`: 32 cycles (Mesa has no fixed wait after barriers).
   - After `BRA`: **16 cycles** (listings show 16 after forward guarded branches, 15 after others); **8 cycles** before a fallthrough merge target (listings show 8..17).
- **The 32-cycle pre-use gap:** Across all 14 straight-line sequences, NVIDIA leaves **32 cycles** directly before the first instruction that consumes globally loaded data, regardless of how many cycles earlier the load issued (read in a listing; reason unknown). A global load placed directly before its consumer cannot fit 41+ cycles into one 32-cycle field without an intervening instruction.
- **`LD.E.128` to `BAR.SYNC` with a wait of 1:** In Session 7, one block of 256 threads tried 32, 28, 24, 20, 16, 14, 12, 10, 8, 6, 5, 4, 3, 2, and 1 cycles, one trial per length (32 twice). All 1,024 numbers were right (**measured on the card**). It holds for **one block whose data came from the L2 cache**. Nobody has tried it with a full die or with loads that miss L2, and it says nothing about memory that somebody stores to after the barrier. So the 401 cycles aren't needed in that case, but this is no license to drop the floor everywhere.
- **What actually happened on silicon:** In Session 5, summing control-word cycles failed completely to predict time in the Q8 sum loop. Two versions differing by 24.06 cycles/panel on paper (expected **43.8 µs** over 1,024 panels at 562 MHz) differed by **1.0 µs** on the card (**measured on the card**). Waiting on memory dominated the loop (79–85 cycles/panel measured vs 37–61 counted). See [state.md](../state.md) and [sessions.md](sessions.md).

---

## Loops and branches

*Branches reproduced on 754 branches (110 targeting a group-leading control word) across compiled listings. Loop kernels compiled without `ptxas` ran bit-exact on GK210 (**measured on the card**).*

- `BRA` encodes a signed 24-bit byte offset from bit 23, relative to the word immediately following the `BRA`. When the target is the first instruction of a 64-byte group, the target offset points to that group's **control word**.
- Divergent intra-warp paths reconverge via `SSY` and `.S` suffixes. Our compiler refuses `SSY`/`.S` and accepts only warp-uniform loops or single-instruction predicated stores/moves where lanes do not diverge across barriers or shuffles.
- **Address arithmetic inside loops:** Computing panel addresses from scratch with `IMAD.CC`/`IMAD.HI.X` chains added ~11 cycles/panel on paper compared to incrementing a 64-bit pointer with `IADD.CC`/`IADD.X` (`25.75` vs `37.125` paper cycles/panel, counted).
- **Waits across loop edges:** Pending latencies at the end of a basic block must propagate across every outgoing edge (taking the maximum across incoming paths). Dropping `fresh`-load tracking on one path of a diamond or letting a short overwrite pull a register's ready time earlier produces under-scheduled code.
- **Divergence stack (`0x1e`):** When a branch can split lanes within a warp, `ptxas` emits `EIATTR_CRS_STACK_SIZE = 0x210` (that one parted path takes 16 of those `0x210` bytes is read off `ptxas`, undocumented).

---

## Shared memory and barriers

*Hardware limits from a document (whitepaper p. 7, 13; Tuning Guide p. 4–5). Shared-memory cubin layout read in a listing. Probe cubins of our own, which aren't in this tree, with shared memory and barriers ran right on die 0 in Sessions 7 and 7b (**measured on the card**).*

- **Capacity:** GK210 doubles GK110's on-chip shared/L1 SRAM to **128 KB per SMX**, configurable as 112/16, 96/32, or 80/48 KB. The per-block ceiling remains **48 KB (49,152 bytes)** (whitepaper p. 7, 13).
- **Bank width:** Shared memory defaults to **4-byte bank mode** (128 B/clock per SMX). Enabling **8-byte bank mode** (`cuCtxSetSharedMemConfig` / `cudaFuncSetSharedMemConfig`) doubles bandwidth for 64-bit loads/stores (`LDS.64`, `STS.64`) to **256 B/clock** per SMX (whitepaper p. 13; Tuning Guide p. 4–5).
- **Without a barrier, warps run in any order:** Nothing says which warp of a block comes first between two barriers. If one warp reads bytes that another writes, put a `BAR.SYNC` between the two, even if every run so far was right (see [mistakes.md](mistakes.md), 15).
- **`SHFL.IDX` uses the low 5 bits of its index (measured on the card, Session 7).** Indices 0..63 and `0x40`, `0x80`, `0xf0`, `0xff`, `0x100`, `0x80000000`, and `0xffffffff` all picked lane `idx & 31`, with one index for the whole warp and with different ones. All 1,024 words agreed, so a mask before the shuffle isn't needed.
- **Barrier vs shuffle uniformity:** `SHFL` operates within one 32-lane warp, so branches on `threadIdx.x >> 5` (warp ID) are safe for `SHFL` when block width is a multiple of 32 (or 1D). `BAR.SYNC 0x0` synchronizes the **entire thread block (CTA)**; branching or predicating a barrier on warp ID deadlocks multi-warp blocks.
- **Barrier count:** QMD holds a 5-bit barrier count (0..31); PTX numbers barriers 0..15 (16 max, from memory of PTX, unconfirmed on silicon).
- **Dynamic shared memory:** Static and dynamic shared memory share the same 0-based byte address space in SASS; static `.nv.shared` occupies bytes `0..static_size`, shifting dynamic allocations upward.

---

## The read-only cache (`LDG` and `TEXDEPBAR`)

*Architecture from a document (whitepaper p. 12, 14; Tuning Guide p. 6). Instruction behavior read in listings. Performance effect partially observed in Session 5 (**measured on the card**).*

- **No texture setup required:** On GK110/GK210, `LDG` reads global memory through the 48 KB per-SMX read-only (texture) cache using a plain 64-bit pointer — no texture object, surface descriptor, or extra constant-bank slot is needed (Tuning Guide p. 6; verified against NVIDIA cubins whose `.nv.constant0` is identical to `LD.E` cubins). The only extra cubin metadata is `.nv.info.<entry>` tag `0x25` listing `LDG` offsets.
- **Incoherent with writes:** The read-only cache is not coherent with global stores. Any buffer loaded with `LDG` must never be written by the kernel, another kernel, or the host for the duration of the launch (Tuning Guide p. 6).
- **Synchronization (`TEXDEPBAR`):** `LDG` returns immediately and tracks open requests in a per-warp FIFO. Registers targeted by an open `LDG` must not be read or overwritten until `TEXDEPBAR n` drains the queue to at most `n` open loads.
- **Observed pairing and predication rules (read in listings):**
  - Every `LDG.*.T` is immediately followed by another `LDG` (1,440 of 1,440 cases in our listings).
  - Dynamically predicated `LDG` instructions appear to increment the open-load counter even when the guard is false (NVIDIA's own listings are only balanced if they do). Static `@!PT LDG` never appears in archived listings and should be refused.
- **Card evidence so far:** In Session 5, our `LD.E.128` sum kernel took **6.9% to 17.1% less time** than our earlier CUDA version of the same sum (built with `ptxas`, `LDG.E.128`) on a single warp (as a share of its time), whereas the CUDA version took **5.5% and 5.2% less time** than ours on full-die 16 MiB sweeps (as a share of ours), measured on die 0 at 562 MHz. Whether the CUDA version's 5% full-die edge comes from `LDG` vs L2, fewer registers (42 vs 52), or in-flight load depth is not yet separated.

---

## Registers against warps per SMX

*Formula from a document (`cuda_occupancy.h:1324-1338`, verified across all 258,048 `(threads, regs)` pairs). Per-block ceiling `65,536` and `largest_block` verdicts **measured on the card** in Sessions 4 and 5.*

Do not confuse GK210's two register limits: **131,072** registers per SMX vs **65,536** registers per block (`CU_DEVICE_ATTRIBUTE_MAX_REGISTERS_PER_BLOCK`, attribute 12).

For one block on Kepler (`sm_37`):
1. `warps = ceil(threads / 32)`.
2. Each warp allocates `ceil(32 × regs / 256) × 256` registers (granularity of 256 regs/warp = **8 regs/thread**).
3. For the single-block admission check, round `warps` up to a **multiple of 4** (four warp schedulers / partitions).
4. `rounded_warps × warp_regs <= 65,536`.

Example: 257 threads (9 warps) at 192 regs/thread looks like `9 × 6,144 = 55,296`, but rounds to 12 warps = `73,728 > 65,536` and fails. Up to 256 threads, any count up to 255 regs fits; above 256 threads, the max registers per thread steps down every 128 threads: **168, 128, 96, 80, 72, 64**.

### Occupancy for 256-thread blocks (8 warps) on GK210

| Regs / thread | Allocated / thread | Regs / 256-thread block | Max blocks / SMX (131,072 regs) | Max warps / SMX | Driver 470 measured `largest_block` |
|---:|---:|---:|---:|---:|---:|
| 33..40 (or 42→48) | 40 (48) | 10,240 (12,288) | 8 (cap: 64 warps) | 64 (100%) | **1,024** at 42 regs (`12,288`/block, measured) |
| 49..56 | 56 | 14,336 | 8 (cap: 64 warps) | 64 (100%) | **1,024** at 52 regs (`14,336`/block, measured) |
| 57..64 | 64 | 16,384 | 8 | 64 (100%) | — |
| 65..72 | 72 | 18,432 | 7 | 56 (87.5%) | — |
| 73..80 | 80 | 20,480 | 6 | 48 (75%) | — |
| 81..88 | 88 | 22,528 | 5 | 40 (62.5%) | **640** at 81 regs (`22,528`/block, measured) |
| 89..96 | 96 | 24,576 | 5 | 40 (62.5%) | — |
| 97..128 | 104..128 | 26,624..32,768 | 4 | 32 (50%) | — |

Moving from 52 to 56 registers or from 74 to 80 registers costs zero occupancy on GK210. Crossing 64, 72, 80, or 96 drops one 256-thread block per SMX.

---

### Warps in flight

*Limits from a document (whitepaper p. 7; Tuning Guide p. 5; `cuda_occupancy.h` of CUDA 11.4). The example is counted. That warps in flight decide a kernel's time is a guess from our models, not measured alone.*

Take blocks of 128 threads (4 warps) with 64 registers a thread and 20,480 bytes of shared memory. The registers allow 16 blocks. Shared memory allows only 5, because 114,688 / 20,480 = 5.6. So 20 warps are resident, 5 per scheduler, and the registers for the other 44 stay empty.

In general, the smallest of four limits decides how many blocks an SMX holds:

| Limit | Blocks per SMX |
|---|---|
| Registers | A fourth of the 131,072 belongs to each scheduler: `floor(32,768 / regs per warp) × 4 / warps per block`, rounded down |
| Shared memory | `floor(split / bytes per block)`, with the bytes rounded up to 256 and a split of 112, 96, or 80 KB |
| Warp slots | 64 warps, 16 per scheduler |
| Block slots | 16 blocks |

- **Don't mix up the two register rules.** Rounding a block's warps up to 4 only decides whether one block may launch. It doesn't count for how many fit, so a block of 2 warps takes the registers of 2.
- **The split:** The header assumes 112 KB when a kernel states no preference. We haven't measured what driver 470 really sets.
- **Why it matters (guess):** A warp spends much of its time waiting for memory, shared memory, a result, or a barrier. Others have to fill those cycles. If one block alone takes `T` cycles and one warp has `S` issue slots, a scheduler needs about `T / S` warps to stay busy. Below that, the time follows the waits, and fewer slots help little.
- **What more warps can't fix (guess):** If all warps reach the same phase together, such as a round of global loads, nobody is left to fill it. And blocks of equal length run in waves: with 5 places, 11 blocks run as 5 + 5 + 1, and the last one has the SMX to itself.
- **What to do:** Work out all four limits before you save slots. If shared memory is the smallest, use less of it before you touch registers.

---

## Launch cost, one warp, and a full die

*All numbers below **measured on the card** (Session 5, 25 December 2026, die 0, driver `470.256.02`, 562 MHz core, 2,505 MHz memory, P0, 58–59 °C, 59.13–61.05 W, 1,411 launches, all 642,536 distinct sums verified bit-exact). Timed via `cuEventRecord`/`cuEventElapsedTime` (~0.5 µs resolution, includes launch overhead). Medians after dropping round 0; percentages are relative to the slower version (correcting a 0.3 pp denominator bug in the raw report script). “CUDA” is our earlier CUDA version of the same sum, built with `ptxas`, not a kernel NVIDIA wrote.*

| Panels × vectors | Rounds kept | Ours v2 (81 regs, `LD`) | Ours v3 (52 regs, `LD`) | CUDA (42 regs, `LDG`) | CUDA − v3 (99% CI; noise) | Less time (share of slower) |
|---|---:|---:|---:|---:|---|---|
| `1 × 1` (launch cost) | 56 | 14.7 µs | 14.7 µs | 14.6 µs | −0.1 (−0.3..+0.1; 0.5) | Equal |
| `2 × 6,656` (wide shape) | 56 | 16.8 µs | 16.9 µs | 16.8 µs | +0.1 (−0.1..+0.3; 0.5) | Equal |
| `8 × 845` (wide shape) | 56 | 18.9 µs | 15.9 µs | 17.4 µs | +1.5 (+1.4..+2.1; 0.5) | **Ours v3 (8.6% less)** |
| `64 × 16,384` (full die, 16 MiB) | 24 | 132.5 µs | 131.6 µs | 124.7 µs | −7.3 (−8.2..−6.2; 1.5) | **CUDA (5.5% less)** |
| `8 × 131,072` (full die, 16 MiB) | 16 | 152.8 µs | 152.5 µs | 144.7 µs | −7.9 (−9.2..−6.6; 1.2) | **CUDA (5.2% less)** |
| `1,024 × 32` (1 warp, 0.5 MiB, in L2) | 56 | 163.3 µs | 158.7 µs | 170.7 µs | +12.0 (+11.4..+12.3; 0.5) | **Ours v3 (7.0% less)** |
| `2,048 × 32` (1 warp, 1.0 MiB, in L2) | 56 | 308.8 µs | 303.3 µs | 325.9 µs | +22.6 (+22.2..+23.0; 0.6) | **Ours v3 (6.9% less)** |
| `4,096 × 32` (1 warp, 2.0 MiB, past L2) | 24 | 741.0 µs | 693.5 µs | 836.6 µs | +142.9 (+141.9..+143.6; 1.2) | **Ours v3 (17.1% less)** |

Note: `CUDA − v3` is the median of within-round differences, so its sign can differ slightly from `median(CUDA) − median(v3)` when the two are equal within noise (as in `2 × 6,656`).

Key takeaways from this measurement:

- **Launch overhead** is **14.6–14.7 µs** at 562 MHz. Any kernel with under ~15 µs of compute spends more than half its wall time in launch overhead (at ~5 µs compute, ~75% is launch overhead).
- **One warp is memory-latency-bound:** Subtracting `1,024 × 32` from `2,048 × 32` (both inside the 1.5 MiB L2) removes launch overhead and gives **79** (v3), **80** (v2), and **85** (CUDA) measured cycles per panel vs 37, 61, and ≥25 counted from control words. Past L2 (`4,096 × 32`), ours took 17.1% less time than the CUDA version while `v2 − v3` grew by 41.8 µs (vs 87.7 µs counted).
- **A full die behaves differently from one warp:** On 16 MiB full-die shapes, the CUDA version took 5.5% and 5.2% less time than ours even though ours took less time on one warp. Single-warp wins do not automatically transfer to full-die saturation.
- **Context VRAM overhead:** Opening a Driver API context on die 0 consumed **+4 to +74 MiB** depending on buffer sizes (+52 to +59 MiB for 1-warp timed runs, +73 to +74 MiB for 16 MiB full-die runs, measured on the card in Sessions 4 and 5).

---

## How a file reaches the driver

### Through `libcuda.so.1` (driver `470.256.02`)

*Measured on the card in Sessions 2–5.*

A standalone single-die launcher needs **14 functions** from `libcuda.so.1` (no `libcudart` or toolkit required): six must use the `_v2` suffix because the unsuffixed exports take 32-bit device addresses. Checking kernel attributes adds `cuFuncGetAttribute`; hardware timing adds four event functions (`cuEventCreate`, `cuEventRecord`, `cuEventElapsedTime`, `cuEventDestroy_v2`).

- **Old Linux compatibility:** Driver 470 runs on older distributions. Linking without `DT_RELR` and without `dlsym@GLIBC_2.34` keeps standalone workers at **glibc ≤ 2.16** (counted from ELF symbol versions).
- **Process-ending statuses:** CUDA 11.4 requires a new process after statuses **700, 702, 714–719, and 911** (from `cuda.h`). Our launchers also quarantine the process after any failed `cuCtxSynchronize`, uncertain launch, or driver contradiction.

### Without `libcuda` (kernel interfaces)

*From a document (Linux 7.4-rc7 `nouveau`, NVIDIA 470.256.02 open kernel shim, `open-gpu-kernel-modules` 515.43.04, `open-gpu-doc`, `gdev`). Nothing executed against `/dev/nvidia*`.*

| Interface | Can launch GK210? | Findings |
|---|---|---|
| `nouveau` (Linux 7.4-rc7) | **No** | Rejects GK210 chip ID `0xf2` (`base.c:3318-3366` lists only `0xf0`/`0xf1`). Even if forced, `gf100_gr_intr` silently logs and unstalls PGRAPH traps (`ILLEGAL_MTHD`, `ILLEGAL_CLASS`, `DATA_ERROR`, `DISPATCH`, `SKED`) without killing the channel |
| `/dev/nvidia-uvm` or `nvidia-drm` alone | **No** | UVM only manages VA/migrations on an existing RM channel; `nvidia-drm` only does modeset/GEM/PRIME |
| Direct RM `ioctl`s (`/dev/nvidiactl`, `/dev/nvidia0`) | **Only path (high risk)** | `nvidia/nv.c` forwards `NV_ESC_RM_*` into the 41.6 MB closed `nv-kernel.o_binary`. Struct layouts are undocumented and shift between branches (`NV_CHANNELGPFIFO_ALLOCATION_PARAMETERS`: 32 B in 313 → 304 B in 515 → 368 B in 570). Driver 470 `nv-mmap.c` requires `vm_pgoff == 0`. Kepler uses 40-bit VA, 4 KiB sysmem GPFIFO, no GPU page faults, and a plain `GPPut` doorbell at `USERD + 0x8c` (no `workSubmitToken`). Needs a read-only `ioctl` trace of 470 before writing any calls |

---

## The launch descriptor (QMD) and command submission

*From a document (`cla0c0qmd.h` layout `00_06`, Mesa 22.3.6, Linux 7.4-rc7 `nvc0_fence.c`). Bytes match Mesa's function on 48 random requests and `nvc0_fence_emit32` on all 6 fence words. **Never submitted to a GK210.***

The card starts a kernel from a 256-byte Queue Meta Data (QMD) descriptor aligned to 256 bytes:

| Bits | Field | Notes |
|---|---|---|
| 256 (32 wide) | `PROGRAM_OFFSET` | Byte offset from code base (multiple of 128 in Mesa) |
| 384, 416, 432 | Grid `x, y, z` | 32, 16, 16 bits |
| 544 (18 wide) | `SHARED_MEMORY_SIZE` | Bytes, multiple of 256 |
| 592, 608, 624 | Block `x, y, z` | 16 bits each |
| 640..647 | Constant bank valid bits | 8 slots (`0..7`) |
| 669 (3 wide) | L1 / shared split | 1, 2, or 3 (16, 32, or 48 KB shared on GK110; GK210 adds +64 KB) |
| 928 + 64·i | Constant bank `i` | 32-bit addr lo, 8-bit addr hi at +32, 17-bit byte size at +47 |
| 1440, 1472 | Local memory low / high | 24 bits each |
| 1467 (5 wide) | `BARRIER_COUNT` | 0..31 in field (16 in PTX) |
| 1496 (8 wide) | `REGISTER_COUNT` | 4..255 in Mesa (255 = `RZ`) |
| 1504 (24 wide) | `CRS_STACK_SIZE` | Mesa writes `0x800` |
| 1528 (8 wide) | `SASS_VERSION` | Mesa writes `0x30` |

Mesa also sets 14 assumed values: six cache-invalidation fields (bits `250..253` and `255` set to `1`; bit `254`, instruction-cache invalidate, set to `0`), both `SYSMEMBAR` types, call limit, L1 split, call stack size `0x800`, `SASS_VERSION = 0x30`, and both version fields left at 0 despite layout `00_06`. [experiments/dispatch](../../experiments/dispatch/README.md) writes all 30 fields and names the origin of each.

### Command stream (102 words)

Compute class `0xa1c0` is bound to subchannel 1 (`header = form<<29 | count<<16 | subch<<13 | method/4`), implemented in [experiments/submission](../../experiments/submission/README.md):

| Part | Words | Methods / purpose |
|---|---:|---|
| Setup | 90 | Bind `0xa1c0`, stack address/size/mask (for 64 warps/SMX), local/shared windows (`0xff000000`, `0xfe000000`), code base, `0x310 = 0x400`, 64 writes to `0x248` (undocumented firmware init), constant and code flushes |
| Launch | 6 | `0x2b4` (QMD address ÷ 256), `0x2bc = 3` (launch; bit meanings unpublished), `0x110 = 0` (`SERIALIZE` — stalls front end only, does not notify CPU) |
| Fence | 6 | Subchannel 0 (`NV906F` `SEMAPHOREA..D` + `NON_STALL_INTERRUPT`): writes sequence number to coherent host memory with `OPERATION_RELEASE` and `RELEASE_WFI_EN` |

---

## What is still open

1. **Instruction cache size:** Undocumented for GK210; unknown where large unrolled loops start missing L1 I-cache.
2. **Real load, `TEXDEPBAR`, and barrier latencies:** How long a barrier takes, what the 32-cycle pre-use gap actually does, and whether a wait of 1 between `LD.E.128` and `BAR.SYNC` also holds on a full die and past L2 (Session 7 showed it for one block from L2).
3. **Loads in flight per warp (MLP knee):** Where per-load latency stops scaling down (k = 2, 4, or 8) for 4 B, 8 B, and 16 B loads across L2 and the read-only cache.
4. **Why the CUDA version took 5.5% and 5.2% less time on full-die Q8 sums:** Separating `LDG` vs L2, 42 vs 52 registers, and in-flight load count on silicon.
5. **Dual-issue hardware rules:** Which instruction pairs (`0x04`) besides `FMUL+FMUL` actually dual-issue on GK210, and whether any pair corrupts state or serializes silently.
6. **Per-pipe SMX throughputs:** Exact warp/clock ceilings for shifts, `IMAD`, conversions, `SHFL`, `FMUL`, and `FADD` at 64 warps/SMX. For `I2F.F32.S8` we only have an estimate.
7. **Shared memory bank mode in practice:** Measuring 4-byte vs 8-byte mode bandwidth (`LDS.64`/`STS.64`) and bank conflicts. The slots of an `LDS.128` are the same in both modes (Session 7b).
8. **Unrun features in our own cubins on driver 470:** The CUDA version of the sum, an `LDG` cubin made by `ptxas` (with tag `0x25`), ran on driver 470 in Session 5, confirming no texture binding is needed. Probe cubins of our own, which aren't in this tree, with shared memory (`.nv.shared`) and barriers (`SHF_BARRIERS`) ran in Session 7. What has not yet run on a card is one of our own that uses `LDG` (`0x25`) or relocations (`0xd`/`0xe`).
9. **Other clocks, die 1, and multi-die runs:** All hardware measurements so far are die 0 alone at 562 MHz; boost clocks, die 1, and two-die splits are unmeasured.
10. **Direct submission assumptions:** All 15 hardware assumptions (chiefly whether the channel-release host fence guarantees CPU visibility of kernel writes) and exact 470 RM `ioctl` struct sizes remain unverified on silicon.
