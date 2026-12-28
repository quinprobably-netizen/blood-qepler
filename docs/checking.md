# Building and checking

## What you need

| For | Tools |
|---|---|
| Everything | Linux x86-64 (glibc 2.27+, Haswell/Zen or newer), about **4 GB free memory**, roughly **1 GB free temporary disk space** in a writable `~/.cache/tmp` (not under `/tmp`), Blood 0.0.19 (`5e13f0cd`), `clang` (16+) with `ld.lld`, `gcc`, `patch`, `bash`, coreutils |
| Checkers and drills | Python, standard library only. Tested with 3.14 |
| Sandboxes | `bubblewrap`, with user namespaces allowed. The supervision drill needs Linux 5.3 and a quiet machine |
| Memory-capped steps (4 steps) | `systemd --user` (`systemd-run --user`) for `q8/slices`, `q8/images`, `dispatch/check`, and `submission/check`. Without it, `./test.sh` leaves those four out with a message instead of failing; running their `check.sh` directly needs it |
| New references from NVIDIA's assembler | NVIDIA's CUDA 11.4.3 container and `podman`. **Optional.** The reference files are included |

**Getting Blood 0.0.19:** Blood changes quickly and promises no compatibility before 1.0, so use **0.0.19** (`5e13f0cd`, release of 22 December 2026, MIT, [blood-lang.org](https://blood-lang.org)). From [Blood's repository](https://github.com/anomalyco/blood) and [Releases](https://github.com/anomalyco/blood/releases): download `blood-0.0.19-linux-x86_64.tar.gz` (`125,343,511` bytes), check its SHA-256 digest:

```text
1ed9c1a22f26a5de04901a0cd2ac4e5dc86fc74dc1151231d30cc01f88a1b9c8  blood-0.0.19-linux-x86_64.tar.gz
```

(matching upstream `SHA256SUMS.txt`; the `blood` binary inside is `64eca06fd298496edcc7b99600f6f7dbee20939b64cfa46b2c255155e76c573d`), and unpack `blood` and its precompiled `std-store/` (`std-store/sysroot.k2`) together in one directory (such as `~/.local/blood`).

**How scripts find Blood ([find-blood.sh](../find-blood.sh)):** the shell scripts you start check `BLOOD_DIR` first, then `blood` on `PATH` (following symlinks to its unpacked directory), then `~/.local/blood`. `BLOOD_DIR` must be the directory holding `blood` and `std-store/`, not the `blood` binary itself. If Blood is missing or not 0.0.19, `find-blood.sh` exits 69 with a clear message. Python tools that you run on their own, such as `experiments/globals/controls.py`, take `blood` from `PATH`.

Checks build in temporary copies under `~/.cache/tmp` (ignoring `$TMPDIR`) and leave the source tree alone. `./test.sh` refuses to start if `~/.cache/tmp` resolves below `/tmp`, because the sandboxes mount a fresh `tmpfs` over `/tmp`.

### What the sandboxes promise (and what they don't)

| What runs | Network | `/dev` and NVIDIA's libraries | Host files |
|---|---|---|---|
| `driver`, `runtime`, `dispatch`, `submission`, `swap`, `swapbind`, `q8bind`, `dual`, `q8_fused`, `pairrun`, `pairq8` | None | Own `/dev`, libraries masked | The box can write only to scratch folders |
| The compiler's steps (`compiler_check`) | None | Own `/dev`. The box starts empty and holds only the tools it names, so there is nothing to mask | The box can write only to scratch folders |
| `controlflow`, `supervision`, `q8/slices`, `q8/check.sh`, `driver/abi.sh`, `validation/check-images.sh`, and the Python checkers where they run a built writer | None | Own `/dev`, libraries masked | Readable, and the box can write only to scratch folders |
| `sm37/*`, `checker/native.sh`, `experiments/q8/test.sh` and `compare.sh`, `validation/check-names.sh` | None | Own `/dev`, libraries masked | **Writable.** The box keeps programs off the network and the card, not off your files |
| `experiments/globals/check.sh`, `check-links.py`, `check-packages.py`, `check-lock.py`, the Python tests under `q8/independent`, `q8_ftz` and `validation`, the Python around the boxes, and `test.sh` itself | **As yours** | **No sandbox** | **As yours** |

"Masked" means that `/dev/null` is mounted over every file whose name begins like NVIDIA's libraries and programs (`libcuda`, `libnvidia`, `nvidia-` and a few more) in the usual places below `/usr`. A driver installed somewhere else, such as under `/opt`, stays visible. These are fences against mistakes in our own checks, not a place to run code you don't trust: they don't filter system calls, and boxes that show your files can read them. Inside a box, the empty `/dev` keeps a launcher off a real card. Outside one there is only the lock below, and it stops accidents, not somebody who means to. `experiments/pairrun/parent.py` also uses `bwrap`, to get a process namespace of its own, and that is not a sandbox.

`python3 -IB check-lock.py` reads the whole tree and builds nothing. It fails if a program root can reach a `cu*` driver symbol without calling `k80_fake_driver` (itself, or through one listed library), if a package links a library named `cuda`, if a script that is not on its short list names `libcuda`, or if `ctypes` loads a library outside the listed places. `--selftest` plants 17 such mistakes, the first being an unlocked launcher that an earlier draft held, and requires each to be noticed. It reads text, so it catches mistakes, not somebody who sets out to get round it. The one unlocked program root is `experiments/q8bind/link`, built to compare its imports and the widths of its C functions. It is linked under a library name that nothing provides, so what a run leaves behind can't load a driver. It is never started, and it is removed once its imports are read. Two tests also build programs without the lock that ask for `libcuda.so.1`, to see that they are refused: C programs in `experiments/swapbind/judge.py`, which are never executable, and one mutant of `driver/check.py`. Both are removed right after use, and the lock audit looks for that.

## What to run

`./test.sh` runs everything that needs no NVIDIA software, on a clean copy, in 10 to 30 minutes (about 4 GB free memory). `./test.sh NAME` runs one part, `--list` names them all, and `--campaigns` adds the planted bugs, which takes hours. On a busy machine, `pairrun/drill` and `pairq8/drill` each have a timing-sensitive check that can occasionally refuse a request for another valid reason than expected; if that happens, run that step once more (`./test.sh pairq8/drill` or `./test.sh pairrun/drill`). Or run a part by hand:

| Command | What it checks | Needs |
|---|---|---|
| `sm37/check.sh` | The pointwise image writer against the frozen hashes | a minute |
| `driver/check.sh` | The driver binding against a fake `libcuda.so.1` | a minute |
| `driver/check.sh --mutants` | 13 deliberate mistakes in the binding | a minute |
| `runtime/check.sh` | Planner and session, each driver call failing once | a minute |
| `supervision/run.sh` | The guard: kills, freezes, silent sensors | 20 seconds and a quiet machine |
| `experiments/compiler/check.sh` | The compiler, optimized | up to a few minutes and 3 GB of memory |
| `experiments/swap/check.sh` | The exchange kernel, writer and launch contract | a few minutes |
| `experiments/q8/test.sh` | The Q8 panel sums | 15 seconds |
| `experiments/dispatch/check.sh` | The launch descriptor against stored answers of Mesa's code. With `MESA` set to an unpacked Mesa 22.3.6 it runs that code again | 15 seconds |
| `experiments/submission/check.sh` | The simulated card. With `MESA`, and `KERNEL` set to an unpacked Linux 7.4-rc7, also the command words against Mesa's and nouveau's own code | a minute or so |

Each folder's README has the rest.

## Why the tests look like this

There is no card in the loop, so a green test has to mean something without one. Five habits came out of that.

**Compare with something that has another author.** Images are compared with NVIDIA's assembler byte by byte. Descriptors are compared with Mesa's own code, compiled from its source. Results are compared with a Python calculation that shares no code with the kernels.

**Break the program and see who notices.** Most parts come with a list of planted bugs: one condition removed, one constant changed. Each has to fail the test that was named for it in advance. A test that fails for another reason, or a run that breaks off, doesn't count. This found many tests that passed without checking anything.

**Let the fake misbehave.** The fake driver library checks every argument, fails any chosen call, reports success and does nothing, loses bytes in a copy, and hangs. A launcher that only survives a friendly driver hasn't been tested.

**Assume silence is a failure.** Buffers start with values that can't be a right answer. Outputs are read twice, the second time over the opposite of the first.

**Keep "can't tell" apart from "no".** Searches that give up say `SearchLimit` and never count as proof. Unknown timing is `TimingUnproven`. A run without evidence is a failed run.

## What no test here can show

- That a K80 loads the other images as it loaded the first six (the four pointwise images and both Q8 sums), or runs any of them for days.
- That a schedule is safe. The interpreters ignore the control words. The timing checker is outside this release.
- That driver 470 behaves like our fake.
- Any speed. The timings in [state](state.md) were measured separately on a K80.
