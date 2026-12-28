#!/usr/bin/env bash
# Everything this package claims, from a copied folder. Needs blood, the clang it links with, and Python 3.10 or later.
#   check.sh            development tests
#   check.sh --release  optimized tests
# The program is the release build, which keeps the overflow, bounds and assertion checks.
# No CUDA toolkit, driver, device or network. NVIDIA's files in fixtures/ are only read.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
mode=${1:---dev}
[[ $mode == --dev || $mode == --release ]] || { echo "usage: check.sh [--dev|--release]" >&2; exit 2; }
here=$(cd "$(dirname "$0")" && pwd)
base=${XDG_CACHE_HOME:-$HOME/.cache}/tmp
mkdir -p "$base"
work=$(mktemp -d "$base/globals-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{src,home/cache,tmp}
cp "$here"/*.blood "$here/blood-lint.json" "$work/src/"
# A cache of its own. Blood 0.0.19 can take another source's binary from a shared one.
export HOME="$work/home" XDG_CACHE_HOME="$work/home/cache" TMPDIR="$work/tmp" BLOOD_NO_VERDICT_CACHE=1
blood --version
cd "$work/src"
blood check
blood lint
blood test --engine vm
blood test --engine native "$mode"
blood build --release globals.main -o ../emit
python3 -IB "$here/resolve.py" listing "$here/fixtures"
python3 -IB "$here/damages.py" "$here/resolve.py" "$here/fixtures"
python3 -IB "$here/damages.py" "$here/resolve.py" "$here/fixtures" bits
python3 -IB "$here/resolve.py" emit ../emit "$here/fixtures"
python3 -IB "$here/controls.py" .
echo "globals check passed ($mode)"
