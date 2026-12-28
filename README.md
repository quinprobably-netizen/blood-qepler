# blood-qepler

*By FrankenLABS.* A compiler, launcher, and test bench for the Tesla K80 (`GK210`, `sm_37`), written in [Blood](https://github.com/anomalyco/blood).

NVIDIA dropped Kepler after CUDA 11 and driver branch 470, yet K80 cards are cheap, hold 24 GB of memory, and still do arithmetic. This project builds finished Kepler machine code directly from Blood—without `nvcc` and without `ptxas`—alongside a standalone `libcuda` launcher, a safety guard, and an offline model of direct command submission. Today the compiler finishes only 14 instruction sequences it already knows and drafts anything else.

**Release scope.** This build includes the straight-line compiler, control-flow proofs and fixed-size Q8 examples. The scheduler, loop compiler and loop image writer depend on separate measurement data and stay outside the release. The K80 measurements for those experiments are historical results. You cannot reproduce them with this package.

## What it can't do (and what has run on a K80)

> [!WARNING]
> **This is not a drop-in CUDA or cuBLAS replacement, and nothing in this tree is built to run on a real GPU.**
>
> - **Launchers in this tree are built for our fake library.** Every launcher and worker here imports `k80_fake_driver`, a lock symbol that NVIDIA's driver doesn't export. The lock stops accidents, not somebody who means to. **The live launcher builds and the Q8 sum timing program that ran on our K80 are not included in this tree.** Do not expect a ready-to-run GPU launcher here.
> - **Untested on hardware.** The fused Q8 kernels, two-die splits, direct submission and five paths through the experimental sum still lack card results.
> - **Right results are not a proof of timing.** Control-word cycle counts did not predict loop time on silicon (43.8 µs counted vs 1.0 µs measured over 1,024 panels), and right sums don't prove waits always suffice. Don't point experimental code at hardware you care about.

**What actually ran on a K80** (25 December 2026, one die, driver 470.256.02; the launch logs and timing records aren't published):

- **Four pointwise images** (bytes equal NVIDIA's `ptxas`): 4 × 513 right values (measured on the card).
- **Two Q8 sums compiled and packaged solely by Blood** (`q8-sum grouped`, 81 registers, and `q8-sum`, 52 registers; no NVIDIA tool touched them): 1,070,908 right sums in 7 launches of `q8-sum grouped`, then 642,536 different right sums when both were timed at 562 MHz beside our earlier CUDA version of the same IEEE sum, built with `ptxas` (42 registers; not a kernel NVIDIA wrote). 1,059 of the 1,411 launches in that run were of our two sums (measured on the card).
- **Measured speed at 562 MHz depends on size:** `q8-sum` took 8.6 % less time than the CUDA version at 8 × 845 and 6.9 % to 17.1 % less on long single-warp sums; at 2 × 6,656 no difference exceeded noise; on full-die 16 MiB sweeps **the CUDA version took 5.5 % less time at 64 × 16,384 and 5.2 % less at 8 × 131,072**. All eight sizes, how they were measured, and what they don't show are in [docs/state.md](docs/state.md).

On 26 December, small measuring kernels that aren't part of this release ran on the same die too; [docs/book/sessions.md](docs/book/sessions.md) says what they answered.

## Try it

No GPU and no NVIDIA software needed. Checks build and test offline in temporary copies under `~/.cache/tmp` using a fake `libcuda.so.1` (see [docs/checking.md](docs/checking.md) for exact sandbox boundaries).

You need Linux on x86-64 (glibc 2.27+, Clang 16+, Haswell/Zen or newer, per Blood's docs), about **4 GB of free memory**, roughly **1 GB of free temporary disk space** in a writable `~/.cache/tmp` (not under `/tmp`), and:

- **Blood 0.0.19** (`5e13f0cd`, release of 22 December 2026, MIT, [blood-lang.org](https://blood-lang.org)): download `blood-0.0.19-linux-x86_64.tar.gz` (`125,343,511` bytes) from [Blood Releases](https://github.com/anomalyco/blood/releases), verify its SHA-256 digest (`1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8`, matching upstream `SHA256SUMS.txt`), and unpack `blood` and its precompiled `std-store/` together in one directory (such as `~/.local/blood`). The shell scripts you start find Blood through [find-blood.sh](find-blood.sh): `BLOOD_DIR` first (must be the unpacked directory holding `blood` and `std-store/`, not the binary itself), then `blood` on `PATH` (resolved through symlinks), then `~/.local/blood`.
- `clang`, `ld.lld`, `gcc`, `patch`, Python 3.14, and `bubblewrap` (with user namespaces allowed).
- `systemd --user` (`systemd-run --user`) for four memory-capped steps (`q8/slices`, `q8/images`, `dispatch/check`, `submission/check`). Without it, `./test.sh` leaves those four out with a message rather than failing.

```sh
sm37/check.sh          # build the pointwise image writer and check its four cubins (~1 min)
driver/check.sh        # test the driver binding against a fake libcuda.so.1 (~1 min)
runtime/check.sh       # test the launcher session with every driver call failing once (~1 min)
./test.sh --list       # list every offline check step
./test.sh              # run the whole offline suite (10 to 30 minutes)
```

On a busy machine, `pairrun/drill` or `pairq8/drill` can occasionally refuse a request for another valid reason than expected; re-run that single step once (`./test.sh pairq8/drill`). [Building and checking](docs/checking.md) lists the checks in this release and optional Mesa / Linux / CUDA comparisons.

## The Tesla K80 book

[docs/book/README.md](docs/book/README.md) collects what we found out about GK210 (`sm_37`) from listings, public documents, and real card runs, with claims marked as measured on the card, counted, read in a listing, from a document, or guess:

- [card.md](docs/book/card.md): hardware limits, cubin ELF format, instruction encodings, control words, waits, dual-issue pairs, caches, register occupancy, measured launch and loop times, `libcuda` / kernel interfaces, and the 256-byte QMD launch descriptor.
- [sessions.md](docs/book/sessions.md): what ran in each hardware session on our K80, what it proved, and what surprised us.
- [mistakes.md](docs/book/mistakes.md): sixteen assumptions that failed (paper cycles, provers, waits, tests, power, guards) and what to do instead.
- [running.md](docs/book/running.md): passive cooling, power and heat limits, chunk pacing, lost-GPU symptoms, watchdogs, and post-fault steps.
- [related.md](docs/book/related.md): other open K80 tools, patches, and guides, including our offline encoding comparison with KeplerAs.
- [sources.tsv](docs/book/sources.tsv): where the book's claims come from—files in this tree or public documents where there are some, and `not included` for measurements and logs that aren't in this release.

## Where it stands

| Part | What works | How we know |
|---|---|---|
| Pointwise kernels | Four complete images from Blood | Every byte equals NVIDIA's assembler, under many entry names. Instruction order, registers and control words were copied from `ptxas` output |
| Shared memory, barrier, shuffle | One exchange kernel, 32 variants | Every byte equals NVIDIA's assembler. Instruction order, registers and control words were copied from `ptxas` output |
| Q8 panel sums | Nine fixed-size images | Every byte equals NVIDIA's assembler. Instruction order, registers and control words were copied from `ptxas` output |
| Compiler | Typed kernels to instructions, registers, and order. Finishes 14 known sequences and gives a draft for anything else | 212 of 212 planted bugs noticed (counted) |
| Loops and branches | Code with loops is placed, printed, and proven against a typed program | 124 of 124 planted bugs noticed (counted), and a review's 18 attacks and 9 forgeries refused or named. Earlier versions were wrong, see [state](docs/state.md) |
| Launcher | One request on one die, through the CUDA Driver API (built for the fake library in this tree) | Every driver call was made to fail once against a fake library. **A separate live build without the fake-driver lock ran all four pointwise images on a K80; that live build is not in this tree** |
| Two dies | One request split over both dies, one result or none | Several hundred process pairs on simulated dies. **Never run on a card** |
| Direct submission | 256-byte launch descriptor, 102 command words, and channel fence | Simulated card, 133 of 133 planted bugs noticed (counted). **Never run on a card** |

## Read on

- [How it fits together](docs/how-it-fits.md): one request from typed kernel to checked result, and which part trusts which.
- [State and limits](docs/state.md): full Session 5 numbers, known defects, and what comes next.
- [Building and checking](docs/checking.md): how to run everything and why the tests are built this way.
- [Sources](docs/sources.md): external references and how far each reaches.
- [The K80 book](docs/book/README.md) (and [card.md](docs/book/card.md), which replaces the older [docs/kepler.md](docs/kepler.md)).
- [Project page](site/index.html): single-file HTML overview (`site/`).

## How it was made

Most of the code and text was written by AI models (Claude, GPT, and Gemini models including Neon and Helium) under one person's direction at FrankenLABS, over a holiday weekend in December 2026. Models also reviewed each other's work without seeing the authors' conclusions, and several versions were rejected and rewritten. Read it with that in mind. If something looks wrong, it may well be.

## License

[MIT](LICENSE). Facts about the hardware come from Mesa, envytools and NVIDIA's published class headers, see [sources](docs/sources.md). NVIDIA, Tesla, CUDA and Kepler are trademarks of NVIDIA. This project has nothing to do with NVIDIA.
