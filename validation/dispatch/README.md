# Checking a GK210 request on the host

There are three independent questions. Can the fields hold the inputs? Can Mesa prepare the request? Will our launcher admit it? These checks run without opening a GPU or submitting a command.

Use the project root. Run short Python controls directly. Keep the resulting files in a fresh private directory below `$HOME/.cache/tmp` until both comparisons finish.

## Packed fields and Mesa preparation

[mesa.py](mesa.py) verifies an existing Mesa 22.3.6 archive and the [selection of 17 files](../../experiments/dispatch/reference/upstream.sha256). It writes only the selected files into a fresh directory. It never downloads the archive. The directory named by `MESA` contains the top-level `mesa-22.3.6` folder.

```sh
set -eu
umask 077
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/dispatch.XXXXXXXX")
python3 -IBS validation/dispatch/mesa.py "$archive" "$work/files"
python3 -IBS validation/dispatch/test_layout.py
export MESA="$work/files"
bash experiments/dispatch/check.sh --inputs "$work/inputs"
```

[The Blood checks](../../experiments/dispatch/check.sh) compare a native result with independently prepared structures, generate 64 files and verify the register table. [The Python regression](test_layout.py) pins all 200 request/decision pairs, including the 118 accepted by Mesa preparation. The requests at zero-based indices 62 and 103 leave insufficient space for code and padding. The bank of request 64 extends beyond the address limit. They fit the Mesa fields and fail the stricter launcher rules. A count of 32 cannot fit in the five-bit barrier field. The local policy limits the count to 16.

## Register fit

Run the following jobs in order. The first compiles the [host calculation](occupancy.cpp) in the local, digest-pinned CUDA 11.4.3 image with no network or GPU. The second asks the Blood code for every block size from 1 through 1,024 and every register count from 4 through 255. The final step checks that the two tables cover exactly the same inputs. Use `--subset` only for an explicitly partial Blood comparison.

```sh
bash validation/dispatch/occupancy.sh "$work/decisions"
bash experiments/dispatch/verdicts/emit.sh "$work/verdicts.tsv" --release
python3 -IBS validation/dispatch/policy.py "$work/decisions" --blood "$work/verdicts.tsv"
```

All 258,048 decisions matched when register counts were rounded per warp and warps were grouped in fours. Counting registers per active lane would admit 12,562 extra pairs. The comparison establishes resource limits. Scheduling and throughput need separate measurements.

## Published driver constants and calls

[attributes.py](attributes.py) reads Blood declarations and compiles assertions against a pinned local CUDA header. It also requires an off-by-one change to fail for every number. The syntax-only checks neither link a driver nor look up symbols.

```sh
python3 -IBS validation/dispatch/attributes.py .
```

The recorded check covers nine attributes and two function types. It provides no evidence that a runtime has queried all the right values or enforced the limits.
