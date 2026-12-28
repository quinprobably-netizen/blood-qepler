#!/usr/bin/env bash
# Let the Blood sources write their verdict on every block size and register count, inside box.sh.
#   emit.sh OUT [blood test options]      OUT must not exist yet. With --release the code is optimized
# One row per pair, threads, registers and 0 or 1, separated by tabs, without a head: 1,024 x 252 = 258,048 rows.
# Not part of what release.sh needs. SRC=dir takes other sources, such as an earlier round.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m -- "$1"); shift
[ ! -e "$out" ] || { echo "emit.sh: $out exists" >&2; exit 64; }
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/dispatch-verdicts.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "${SRC:-$here/..}"/*.blood "$work/"
rm -f "$work"/*_tests.blood
cp "$here/verdicts_tests.blood" "$work/"
"$here/../box.sh" "$work" -- blood test --engine native -k "verdict rows" "$@"
[ "$(wc -l < "$work/verdicts.tsv")" = 258048 ]
[ -z "$(cut -f 1,2 "$work/verdicts.tsv" | sort | uniq -d | head -1)" ]
cp -T -- "$work/verdicts.tsv" "$out"
echo "258048 rows, no pair twice, $(awk '$3' "$out" | wc -l) taken, $(sha256sum < "$out" | cut -c-64)"
