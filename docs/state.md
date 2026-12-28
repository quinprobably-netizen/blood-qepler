# State and limits

As of 26 December 2026. The project is a few days old, and this page will age quickly.

## Done on a card

Unless it says otherwise, this was on 25 December 2026, on one die of a Tesla K80 with driver 470.256.02. The launch logs and timing records aren't published, so this tree doesn't let you check them.

**Four pointwise images.** `dequant`, `offset`, `unsigned_weight` and `unsigned_offset` each turned 513 input values into 513 right ones (measured on the card), through a separate live build of the launcher in [driver](../driver) and [runtime](../runtime). `dequant` had already done so in a launch of its own before. These images equal NVIDIA's byte for byte.

**Two experimental Q8 sums, timed against a CUDA version.** The following measurements come from a separate build. The source for those two sums, the scheduler and the image writer are outside this release.

**None of the live GPU programs are in this tree.** Every launcher and worker included in this tree imports `k80_fake_driver` and is built for our fake `libcuda.so.1`. NVIDIA's driver doesn't export that symbol. The lock stops accidents, not somebody who means to. Neither the unlocked pointwise launcher nor the Q8 sum launcher and timing program that ran on our K80 is included here.

- First run: driver 470.256.02 loaded `q8-sum grouped` and ran 7 launches from 1 panel × 1 vector to 256 panels × 4,096 vectors. All 1,070,908 sums were right bit for bit (measured on the card).
- Second run: driver 470.256.02 loaded `q8-sum grouped`, `q8-sum`, and our earlier CUDA version of the same IEEE sum, built with NVIDIA's `ptxas` and not a kernel NVIDIA wrote (below: the CUDA version; 42 registers, keeping subnormals, counted from the image). In 13 starts and 1,411 launches (2 load-only, 3 single launches of `q8-sum` at 10 × 203, 13 × 1,281 and 22 × 4,096, and 8 timed calls of 1,408 launches; 1,059 of the launches were of our two sums and 352 of the CUDA version), all 642,536 different sums were right bit for bit, checked by the judge and by a separate exact whole-number calculation. Every later launch in a timed call matched the first bit for bit.

In every run, a separate process watched clocks, temperature, power and memory and had no reason to stop anything. No GPU fault occurred.

**Small measuring kernels, 26 December.** Kernels that aren't part of this release ran on the same die in two short sessions ([sessions](book/sessions.md), 7 and 7b). Some used shared memory and `BAR.SYNC`. They showed that `SHFL.IDX` uses only the low 5 bits of its index, and what a shared-memory load, a second register from one bank and a pair of `FMUL` cost. The first session stopped itself when the file of right results turned out to be wrong and the card right.

### How the Q8 sum was timed

Each of the 8 timed calls ran rounds of four launches on die 0: `q8-sum grouped`, `q8-sum`, the CUDA version, and `q8-sum` a second time as an equal-image noise check. The order rotated each round and reversed every second set of four rounds so every image took every position equally often. Round 0 was dropped, leaving 56, 24 or 16 rounds per size. Before each launch, the output buffer was overwritten with poison bytes and read back; after each launch, the result was read back and compared bit for bit with the first launch.

Times came from CUDA driver events (`cuEventRecord` before and after the kernel, `cuEventElapsedTime`), which resolve about 0.5 µs (from `cuda.h`) and include launch overhead. For each size, the report took the median of within-round differences against `q8-sum` and its 99 % distribution-free interval. Noise was the larger end of that 99 % interval for `q8-sum` against itself, at least 0.5 µs. A difference counted only when the whole 99 % interval lay outside the noise.

A separate guard process polled die 0 roughly every 110 ms. All 8 timed calls stayed at 562 MHz core clock, 2,505 MHz memory clock and power state P0, at 58 to 59 °C and 59.13 to 61.05 W (all measured on the card). The two shortest calls (`1 × 1` and `8 × 845`) finished in 92 to 93 ms before a reading fell inside, so their clock is known from before and after.

### Measured times on die 0 at 562 MHz

All times below are measured on the card: medians in µs without round 0, then the median within-round difference (the CUDA version minus `q8-sum`) with its 99 % interval and noise floor. Percentages are less time for the faster version relative to the slower one.

| Panels × vectors | Rounds kept | `q8-sum grouped` | `q8-sum` | CUDA version | CUDA − `q8-sum` (99 % CI; noise) | Faster |
|---|---:|---:|---:|---:|---|---|
| 1 × 1 (launch cost) | 56 | 14.7 | 14.7 | 14.6 | −0.1 (−0.3 to +0.1; 0.5) | No difference |
| 2 × 6,656 (wide) | 56 | 16.8 | 16.9 | 16.8 | +0.1 (−0.1 to +0.3; 0.5) | No difference |
| 8 × 845 (wide) | 56 | 18.9 | 15.9 | 17.4 | +1.5 (+1.4 to +2.1; 0.5) | `q8-sum`, 8.6 % less time |
| 64 × 16,384 (full die, 16 MiB) | 24 | 132.5 | 131.6 | 124.7 | −7.3 (−8.2 to −6.2; 1.5) | **CUDA version, 5.5 % less time** |
| 8 × 131,072 (full die, 16 MiB) | 16 | 152.8 | 152.5 | 144.7 | −7.9 (−9.2 to −6.6; 1.2) | **CUDA version, 5.2 % less time** |
| 1,024 × 32 (one warp, in L2) | 56 | 163.3 | 158.7 | 170.7 | +12.0 (+11.4 to +12.3; 0.5) | `q8-sum`, 7.0 % less time |
| 2,048 × 32 (one warp, in L2) | 56 | 308.8 | 303.3 | 325.9 | +22.6 (+22.2 to +23.0; 0.6) | `q8-sum`, 6.9 % less time |
| 4,096 × 32 (one warp, past L2) | 24 | 741.0 | 693.5 | 836.6 | +142.9 (+141.9 to +143.6; 1.2) | `q8-sum`, 17.1 % less time |

### Control-word cycle counts did not predict this loop

Subtracting `1,024 × 32` from `2,048 × 32` (both single-warp sums that fit in the 1.5 MiB L2 cache) removes launch overhead and isolates 1,024 panels of the inner loop:

- **Expected from control words (counted at 562 MHz):** `q8-sum grouped` counts 61.2 cycles per panel, `q8-sum` counts 37.1, and the CUDA version counts at least 24.7 (its texture-load wait length isn't in the control words). Over 1,024 panels, `q8-sum grouped` minus `q8-sum` should be 24,640 cycles, or **43.8 µs** (counted).
- **Measured on the card:** `q8-sum grouped` minus `q8-sum` grew by **1.0 µs** (0.1 to 1.7 µs at the worst ends of both 99 % intervals).
- **Cycles per panel for one warp in L2 (measured at 562 MHz):** **79** (`q8-sum`), **80** (`q8-sum grouped`) and **85** (CUDA version), against **37, 61 and at least 25** counted from control words.
- **Past L2 (`2,048 × 32` to `4,096 × 32`):** `q8-sum grouped` minus `q8-sum` grew by **41.8 µs** measured, against **87.7 µs** counted.

In this loop a warp spends most of its time waiting for memory, not for instruction waits in control words. Paper cycle counts missed the gap between our two versions by a factor of forty and had the wrong sign against the CUDA version on one warp. **Do not read control-word cycle counts anywhere in this repository as speed.** More loads in flight and the path those loads take matter more here, and only timing on a card decides.

### What these runs don't show

- **Other clocks, the other die, or a whole application.** One die, one run, one fixed clock (562 MHz), sums only. Not die 1, not boost clocks, not speed inside a larger program, and not how any of it behaves over hours or days.
- **Time without launch overhead, or short clock dips.** Driver events include launch overhead (`1 × 1` took 14.6 to 14.7 µs) and resolve about 0.5 µs (from `cuda.h`). Clock changes that start and end between roughly 110 ms guard readings don't show, and no reading fell inside the two shortest calls.
- **Five untested paths in `q8-sum`.** 21 of 26 paths through `q8-sum` ran on the card; 5 paths (for panel counts such as 3, 4, 7, 9 or 11) were checked only in an offline interpreter, so their waits were not exercised on silicon.
- **That the waits always suffice.** Right results in 1,066 launches of our two sum kernels are evidence for those inputs, not a proof for all kernels, or for zero, subnormal or infinite inputs.
- **Why the CUDA version is faster on the full die.** It took 5.5 % and 5.2 % less time at 64 × 16,384 and 8 × 131,072. It uses 42 registers and loads through the read-only texture cache (`LDG`), whereas ours use 52 or 81 registers and `LD.E`. Which part explains the 5 % gap hasn't been measured yet.

**Never run on a card:** the fused Q8 kernels, the exchange kernel, the nine fixed-size Q8 sums with NVIDIA's bytes, a request over two dies, and our own submission.

## Done, without a card

- **Images.** Four pointwise kernels, 32 exchange kernels and nine Q8 sums come out of Blood byte for byte like NVIDIA's.
- **Compiler.** It lowers typed kernels, picks registers, checks order, and recognises its own code in NVIDIA's sequences. Its random tests compile and simulate several hundred kernels.
- This release excludes the experimental scheduler, loop compiler and image writer.


- **Launcher.** Planner, session, driver binding and guard pass their tests, including a run in which the process is killed at each of 25 driver calls.
- **Old systems.** We have linked the launcher and both workers so that they need at most glibc 2.16, which matters on the old Linux that driver 470 likes. The [compiler wrapper and package list](../driver/adapter) for that are here, the script that put them together is not.
- **Two dies.** A request can be split over two processes with one common deadline and one result.
- **Submission.** Descriptor, setup, fence and memory bookkeeping run against a simulated card.

## Known defects

**The control-flow proof has been wrong before.** [experiments/controlflow](../experiments/controlflow) compares machine code that has loops with a typed program and says "proven". Reviews of two earlier versions got a yes for wrong programs: through a pointer that was put together from its halves, through a `Proven` that another package had made up, and through a texture load that no thread ever does. The version here refuses all of these. A review of it brought 18 new attacks and 9 forgeries and found no wrong yes, except under conditions that the result itself names. So read those conditions, they are part of the answer. A `Proven` also doesn't say which program it belongs to. Only a `Draft` keeps the two together.

**Smaller ones**

- The register search gives up on some kernels with many loose groups of registers, and says so.
- In the submission model, four tests are weaker than their names suggest.
- Every launcher and worker in this tree is built for the fake `libcuda.so.1`. Each imports `k80_fake_driver`, which NVIDIA's driver doesn't have. The lock stops accidents, not somebody who means to. That's on purpose, and the separate programs that ran on our card are not included here.

## Not known until a card has run it

1. Whether driver 470 accepts all our images. It took six of ours (four pointwise and both Q8 sums). Most of the others equal NVIDIA's bytes, so we expect it.
2. Whether our own schedules are safe. For these we have rules and comparisons, and two sum kernels that gave right results on a K80 (with 5 of 26 paths through `q8-sum` still untried on the card). That isn't a proof.
3. Whether the fifteen assumptions behind direct submission hold, above all this one: when the fence arrives, all results are visible to the CPU.
4. Whether our other kernels are faster than what `ptxas` makes of the same work, or whether our Q8 sum can match the CUDA version on a full die. Identical code can't be faster; any gain has to be measured on a card, since control-word cycle counts did not predict time in the sum loop.

## What comes next

1. An image for the fused Q8 multiply. Its shared memory and barriers need additional support.
2. Closing the 5 % full-die gap on the Q8 sum by testing memory paths and loads in flight on the card, not on paper.
3. A thin layer to a real command queue, or staying on `libcuda`, since Linux's open `nouveau` driver refuses GK210 (from Linux 7.4-rc7 `base.c`).

## If you want to try it on a card

You can't directly from this tree: every launcher here is built for the fake library and locked to it with `k80_fake_driver` (a lock that stops accidents, not somebody who means to), and the live launcher and timing program that ran on our K80 are not included.
