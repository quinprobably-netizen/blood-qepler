# One Kepler launch, as bytes

Writes the 256-byte launch descriptor (QMD), the 512-byte constant bank and the six command words that would start one of our pointwise sm_37 kernels. It works on made-up addresses and stops at bytes: no file, driver call, device or submission. Nothing here shows that a K80 accepts any of it.

    dispatch descriptor|bank|methods|fields KERNEL LANES
    dispatch read descriptor|methods < BYTES

`KERNEL` is `dequant`, `offset`, `unsigned_weight` or `unsigned_offset`, `LANES` 1 to 1024. A refusal gives status 2, a reason on stderr and an empty stdout. `fields` lists all 30 fields with bits, value and where the value comes from.

`read` accepts exactly the bytes this package writes for some launch. Its first complaint is the length. Next comes the lowest bit that none of our descriptors has. Only when all of those are right does it judge the numbers themselves: 1 to 1,024 lanes, code that ends within 32 bits, and addresses in the allowed range.

## Encoding is not validity

| Function | Promises | Takes |
|---|---|---|
| `encode` | Every value fits its field after rounding, and no bit is claimed twice. `pack` cannot refuse the result | Also nonsense, such as a grid of zero |
| `describe` | The same, and every limit below holds | Only launches that pass our rules. Whether a K80 runs them is open |
| `dispatch`, `read` | The same, for one block of our own kernels | The four images |
| `launch_words`, `read_words` | The descriptor's address follows the address rules | Addresses from 4 GiB |

The 48 random requests we compare with Mesa's function test the encoding. Mesa's own tables would let 5 of them through. `describe` takes one of those, because the other four put bank 0 below 4 GiB.

## Limits

[limits.blood](limits.blood) and [address.blood](address.blood) hold them, in four layers. `describe` goes through them in this order and names the first reason it meets. Mesa paths are below `src/gallium/drivers/nouveau/nvc0` of Mesa 22.3.6, pinned by [these hashes](reference/upstream.sha256). `nv50_ir_target_nvc0.cpp` is in `src/nouveau/codegen`. **No layer has been tried on a GK210, and Mesa's files never name it.**

**1. What the bytes can say** (`encode`). Follows from NVIDIA's layout alone.

- Values fit their fields. A first instruction past 32 bits or an address past 40 has no encoding.
- At most 255 registers. `REGISTER_COUNT` has 8 bits, and register number 255 is RZ (decoded by hand from [one listed instruction](../../evidence/sm37/dequant.sass), line 10).
- Eight bank slots, each used once. More than 48 KB of shared memory has no L1 split. Mesa advertises the same number (`nvc0_screen.c:650-651`).

**2. Sense** (`check_logic`, `dispatch`). True for any card.

- Grid and block have at least one thread, and there is some code.
- Buffers are long enough for the lanes, 4-byte values are aligned, no two ranges share a byte, and the scale is finite. [The planner](../../runtime/launch.blood) asks for that too.

**3. Limits of Mesa's software** (`check_mesa`). What Mesa allows itself on this generation. The hardware may allow more, or less.

| Limit | Source |
|---|---|
| Grid up to 0x7fffffff × 65,535 × 65,535 | `nvc0_screen.c:626-628` |
| Block up to 1,024 × 1,024 × 64, and 1,024 threads in all | `nvc0_screen.c:632-635` |
| At least 4 registers. Mesa's compiler never asks for fewer | `nvc0_program.c:691` |
| 32,688 bytes of local memory per thread. Mesa's allocator wants less than 1 MB for 32 threads and their call stack | `nvc0_screen.c:910-915` |
| Banks up to 64 KB, on multiples of 256 | `nve4_compute.c:592,676-677` |
| First instruction on a multiple of 128 | `nvc0_program.c:787-817` |
| Code segment on a multiple of 0x20000 (in `dispatch`) | `nvc0_screen.c:946-947` |

**4. Our own policy** (`check_policy`). The careful side of what we cannot settle.

- **65,536 registers per block, counted the way NVIDIA counts them.** See the next section.
- **16 barriers.**
- **Code and 256 spare bytes end within 32 bits** of the code base, and within the segment.
- **The complete bank fits in 40 bits.** A bank that starts in range still fails if its exclusive end exceeds 2^40. This is why request 64 passes Mesa preparation but fails local admission.
- **Nothing starts below 4 GiB.** Mesa puts its windows for local and shared memory at 0xff000000 and 0xfe000000, while the comment above names 0x1000000 to 0x3000000 as out of reach (`nve4_compute.c:111-120`). Staying above 4 GiB avoids both. The planner has no such rule and no 40-bit limit, so it takes some buffers that `dispatch` refuses, never the other way round.
- **Bank sizes are multiples of 256.**

`describe` cannot know whether the channel has local memory set up, or how long the code really is. The caller says so in `code`.

### Registers of a block

The source is `cuda_occupancy.h` of CUDA 11.4.3, lines 1324-1338, sha256 `54184a88…bd15`. The header itself is not in this package or its build inputs.

1. A block takes `ceil(threads / 32)` warps.
2. A warp takes `ceil(32 × registers / 256) × 256` registers, whether it is full or not.
3. For the check of one block, the warps first go up to a multiple of 4.
4. That product may be at most 65,536.

Step 3 decides some launches. 257 threads with 192 registers are 9 warps of 6,144, so 55,296. As 12 warps they are 73,728, too many. Up to 256 threads, any count up to 255 registers fits. The caps after that are 168, 128, 96, 80, 72 and 64, one step for every 128 threads. Our images need 16,384 at most.

- **Known:** what the header computes, given a limit. For Kepler it uses steps of 256 and four partitions.
- **Not known:** the limit of a GK210. The header gets it from the device at run time, and nobody asked one. 65,536 is also what Mesa's compiler divides among the threads (`nv50_ir_target_nvc0.cpp:269`). Its rule counts single threads, so it would allow 257 with 255 registers. GK210's larger register file per SM is a different number and must not be used here.
- **Where we differ from the header:** it sets 255 registers per thread for Kepler, but that case has no `break` and ends up at 256 (lines 636-643). It also has no minimum. We refuse 256 in layer 1, and fewer than 4 in layer 3.

### Open questions behind the other numbers

Our four images use no barrier, no local or shared memory and only slot 0, so none of these can change their bytes.

| Number | What we have | What we don't |
|---|---|---|
| 16 barriers | The field holds up to 31 (`cla0c0qmd.h:212`, `nve4_compute.xml.h:419`). Mesa writes any count unchecked (`nve4_compute.c:670`) | A source. 16 is from memory of PTX, which numbers them 0 to 15. No file here confirms it, and no test here can |
| 32,688 bytes of local memory | Mesa's allocator. Mesa also advertises 512 KB per thread, which that allocator would refuse (`nvc0_screen.c:653-654`). NVIDIA's field holds 16 MB, the older description 1 MB | The card's own limit, and whether a launch works without the memory that the call stack size 0x800 assumes. We always write that size, also when nothing is local |
| 8 bank slots | The layout has room for exactly eight: valid bits 640 to 647 and entries from 928 to 1,439, with other fields right behind (`cla0c0qmd.h:147-150,203-210`). Mesa asserts the same (`nve4_compute.c:591`) | Mesa puts the user's banks in slots 0 to 6 with a loop that is only a stub in our reference. Its setter runs for all eight |
| 256 bytes after the code | Mesa's workaround for page faults at the end of the segment. Its comment ends in "prefetch ?" (`nvc0_screen.c:963-966`) | The true prefetch distance, and what happens to code that crosses 4 GiB from the base. Mesa's segment stops at 8 MB (`nvc0_program.c:908`) |
| 64 registers and more | NVIDIA's field has 8 bits, and Mesa goes to 255 from GK20A on (`nv50_ir_target_nvc0.cpp:268`) | The older description gives the field only 6 bits, enough for GK104 |

## What is known, and from where

| Part | Status | Source |
|---|---|---|
| Position and width of every field | Known for the layout NVIDIA calls 00_06 | `cla0c0qmd.h:44-232` |
| Bits nobody may set | 1,009, of which 22 have no name in the header. Only for 00_06: in 01_06 and 01_07 some have a meaning, for example 376, 377 and 383 for FP32 | same |
| Class number `0xa1c0` | Known as a number. That GK210 offers it is a hypothesis | `../nv_object.xml.h:207`, `nve4_compute.c:61-64` |
| Command header and method numbers | Known for Mesa's channel, which binds the class to subchannel 1 | `nvc0_winsys.h:13-14,45,65-69`, `nve4_compute.c:929-934` |
| Registers, code bytes, bank layout | Known from NVIDIA's listings of the four images | [evidence/sm37](../../evidence/sm37), hashes in [inputs.sha256](reference/inputs.sha256) |
| 14 field values marked `mesa` | Hypotheses. Mesa writes them for this generation | `nve4_compute.c:631-672` |
| Everything the card needs first | Missing, see below | |

The 14 assumed values are the six cache bits, both barrier types, the call limit, both version fields, the L1 split, the call stack size 0x800 and `SASS_VERSION` 0x30. Two look odd. The layout is named 00_06, but Mesa leaves both version fields at 0, while for GV100 it writes 2 and 2 (`nve4_compute.c:770-771`). `LAUNCH` gets the value 3, and no file here says what its bits mean.

Of the 90 fields with a meaning we list 30. The other 60 stay zero: 35 belong to banks 1 to 7, and 14 of the rest have a name for zero. Those are `SAMPLER_INDEX` (independently), `SHARED_MEMORY_BANK_MAPPING` (four bytes per bank), `THROTTLED`, both `SEMAPHORE_RELEASE_ENABLE`, `CONSTANT_BUFFER_INVALIDATE(0)` (all false), and eight for the format of the two semaphores.

## Constant banks and header bits

- **Bank 0** is all these kernels read: the arguments at 0x140 to 0x15f, and `c[0][0x44]`, which goes into R1 and is never used. We leave 0x44 and everything else below 0x140 at zero. That is right for these four images only. A kernel that asks for its block size or uses a stack would read zeros. Mesa's own compiler puts arguments at offset 0 instead (`nve4_compute.c:526-536`), so its upload code does not fit our images.
- **The size of a bank is a number of bytes.** Mesa writes it unshifted into `CONSTANT_BUFFER_SIZE` for this layout (`nve4_compute.c:596`) and uses another field, counted in 16s, for Pascal (`:580-581`). Our kernels need 0x160 bytes. We say 512, which helps if the card ignores the low bits of the number. It would not help if the card counted in larger units: 512 would then stand for 8 KB in 16s or 128 KB in 256s, far past our bank.
- **Bank 7** is Mesa's. Its compiler makes shaders read driver data there (`nvc0_program.c:632-637`), and it binds the bank for every launch (`nve4_compute.c:683-684`). Our kernels never read it, so its valid bit stays 0. For our kernels, the only differences between our descriptor and Mesa's are bank 7 and the size of bank 0.
- **`hdr[1] & 0xfffff0`** in Mesa's local memory size is stack space its compiler asked for. Mesa fills it for compute programs too (`nvc0_program.c:728-733`), although it uploads no header for them (`:863-866`). It is 0 here because NVIDIA's listings give our images no local memory, stack or frame.

## Not here

A real launch also needs these, and we emit none of them:

- a channel, with the class bound to subchannel 1 (`nve4_compute.c:90-91`)
- local memory and its size, the two windows, and the code base that `PROGRAM_OFFSET` counts from (`:93-124`). The call stack size of 0x800 already assumes that memory
- method `0x310` with 0x400, and 64 writes to `0x248`. The comment there says other firmware commands hang the GPU (`:134-135`, `:147-156`)
- the code, bank and descriptor in memory, then flushes. Mesa follows a code upload with `MEM_BARRIER` 0x1011 on the 3D subchannel (`nvc0_program.c:955-956`). Only after evicting other programs does it also flush code on the compute one (`:940-941`). It flushes constants on the compute subchannel (`nve4_compute.c:565-566`)
- a way for the host to see completion. `SERIALIZE` makes the engine wait, the host learns nothing

## Checks

    experiments/dispatch/check.sh                 # about 15 s. MESA=dir runs Mesa's code again, see reference/run.sh
    experiments/dispatch/check.sh --inputs DIR    # also collect what release.sh needs
    experiments/dispatch/verdicts/emit.sh OUT     # what describe says about every block size and register count

Every step runs inside [box.sh](box.sh): no network, at most 512 MB and two minutes, a read-only root, and an empty home. The Blood output is compared with:

1. Mesa's own launch code, cut from the hashed sources and compiled against [stub types](reference/shim). It is never copied here. Its answers are in [reference/made](reference/made), as the tests that `run.sh` writes.
2. [A reading of the header text](reference/layout.py) in Python, with kernel facts from the listings and limits from Mesa's tables. It knows nothing of our own policy.
3. The envytools positions, read from `nve4_compute.xml.h`.

| Generated tests | Count | Words from |
|---|---|---|
| Encoding | 48 requests, 32 of our own shape, 12 launches | Mesa's function, its macros, its launch code |
| Our four images, five launches each: a plausible driver layout, the lowest and the highest addresses, ranges that touch, random ones | 20 | Mesa's macros and launch code, arguments from NVIDIA's listings |
| Launches that fit the fields and Mesa's tables, 34 at or near an edge and 79 random | 113 | Mesa's function |
| One bank alone, in each of the eight slots | 16 | Mesa's setter |
| Admission for all 48 + 152 requests of Mesa's shape, in one test | 200 | The fields and Mesa's tables allow 118 of them. The launcher separately refuses 16. |

The first four rows give 92 + 20 + 113 + 16 generated tests. With 29 written by hand that makes 270, and three more in `bridge`. Three base addresses fit their fields even though the proposed code tail, bank or code would cross the upper bound. The independent comparison encodes them. Our launcher refuses them.

**The register rule has no independent check in this folder.** Its expected values are worked out by hand from the header's text, with the arithmetic beside them. That catches slips in the code, not a wrong reading. The independent check is NVIDIA's compiled header, which runs elsewhere, on the rows that [verdicts/emit.sh](verdicts/emit.sh) writes: 258,048 decisions of `describe`, one for each block of 1 to 1,024 threads and 4 to 255 registers. `release.sh` makes the optimized code write the same rows and compares their hash.

These references are not fully independent of each other. The first two both take positions from NVIDIA's header, so an error there would pass both. The third has other authors than the header, but Mesa's launch code is from the same Nouveau project. It covers 18 of our 30 fields, 11 at full width and 7 narrower. The other 12 are the cache, barrier, call limit and version fields, all of them among the assumed values.

[bridge](bridge) puts the emitter's four images into one made-up code segment and follows a descriptor back to the right code and arguments. It also compares refusals with the planner.

[release.sh](release.sh) builds the optimized program and needs only Blood, Clang and coreutils. The Python reference also checks unsigned inputs and the five-bit barrier field before encoding.
