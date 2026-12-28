#!/usr/bin/env bash
# The release checks in a disposable copy. MODE= gives development tests (the program is still built with --release). No GPU, driver or CUDA tools.
#   check.sh [main]     check, lint, every test with --release, the release program, its code sections
#                       against the hashes of NVIDIA's listings, and its fact table
#   check.sh path       compiler, q8 and q8compile as three packages, and the nine Q8 cubins
#   check.sh bridge     the same output through the emitters of sm37, swap and q8
#   check.sh large      the larger runs, and the matcher against an earlier one. SHARE=N, default 20.
#                       Any other share has no pinned scores and ends in an error after the tests
# ../compiler_check has the staging, the steps, the box they run in and the larger tests. ROOT as in stage.sh.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
job=${1:-main}
case $job in main|path|bridge|large) ;; *) sed -n '3,9p' "$0" >&2; exit 64;; esac
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/gpuc-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
bash "$here/../compiler_check/stage.sh" "$work/in"
bash "$here/../compiler_check/box.sh" "$work/in" bash steps.sh "$job"
