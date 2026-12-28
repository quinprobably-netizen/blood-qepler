# Tesla K80 Field Manual (`GK210`, `sm_37`)

NVIDIA dropped support for Kepler after CUDA 11 and driver branch 470, and how the K80 actually behaves is scattered across old PDFs, open-source headers, and trial-and-error logs. This book collects what we have found in listings, documents, and runs on a real K80, written for someone starting cold months from now.

## Which page to read

| If you want to know… | Read |
|---|---|
| How the chip, cubins, instructions, control words, caches, registers, and launch descriptors work | [card.md](card.md) |
| What has actually run on silicon, what each run proved, and what surprised us | [sessions.md](sessions.md) |
| Which assumptions failed (paper cycles, provers, waits, tests, power, guards) and what to do instead | [mistakes.md](mistakes.md) |
| Power and heat limits, chunk pacing, lost-GPU symptoms, watchdogs, and post-fault steps | [running.md](running.md) |
| Other people's open tools, patches, and guides for the Tesla K80 | [related.md](related.md) |
| Where the claims come from (files in this tree, public documents, or `not included`) | [sources.tsv](sources.tsv) |

Back to the repository: [blood-qepler README](../../README.md), [state and limits](../state.md), [how it fits together](../how-it-fits.md), [building and checking](../checking.md), and [external sources](../sources.md).

## What the marks mean

Claims in this book are told apart by five marks. [sources.tsv](sources.tsv) lists the main ones with their mark and where they come from:

- **Measured on the card:** observed directly on a real GK210 die running Linux driver `470.256.02`.
- **Counted:** computed by our tools from machine words, headers, or simulator traces.
- **Read in a listing:** observed in `ptxas` 11.4.152 / `cuobjdump` output or reproduced byte for byte against `ptxas`.
- **From a document:** taken from NVIDIA's whitepaper, Kepler Tuning Guide v11.4, CUDA 11.4 headers, Mesa 22.3.6, Linux 7.4-rc7 `nouveau`, or NVIDIA's `open-gpu-doc`.
- **Guess:** not confirmed on silicon or in an authoritative source.

## Ten open questions we cannot answer yet

1. How large is GK210's L1 instruction cache, and at what loop body size do unrolled kernels start missing it?
2. Does GK210's hardware load scoreboard protect `LD.E.128` across `BAR.SYNC` down to 1 cycle on a full die and past L2 (eliminating our 401-cycle floor)? For one block from L2 it worked (Session 7).
3. Why does NVIDIA leave 32 cycles directly before the first use of globally loaded data and 17 cycles after `MOV R1, c[0x0][0x44]`?
4. At what per-warp in-flight load count (2, 4, or 8) does per-load latency flatten for L2 (`LD.E`) vs the read-only cache (`LDG`)?
5. Why did the CUDA version of the Q8 sum take 5.5% and 5.2% less time than ours on full-die 16 MiB sweeps (`LDG` vs L2, 42 vs 52 registers, or in-flight load depth)?
6. Which dual-issue instruction pairs (`0x04`) besides `FMUL+FMUL` (Session 7b) actually dual-issue on GK210 silicon — especially pairs Mesa rejects — and do any corrupt state?
7. What are the real per-pipe SMX ceilings (warps per clock) for shifts, `IMAD`, conversions, `SHFL`, `FMUL`, and `FADD` at 64 warps/SMX?
8. Will driver `470.256.02` accept cubins written by our own writer that use `LDG` (tag `0x25`) or relocations (`0xd`/`0xe`)? Shared memory and barriers worked (Session 7).
9. What caused an unexplained dual-die PCIe bus drop at 74/88 W and 51/45 °C with zero ECC errors, and how do boost clocks, die 1, and two-die splits behave under our kernels?
10. Does direct submission's `NV906F` host-memory fence guarantee CPU visibility of kernel writes on GK210, and what are driver 470's exact kernel-interface struct sizes?
