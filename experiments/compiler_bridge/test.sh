#!/usr/bin/env bash
# Pass the compiler's output through the encoders and containers in sm37/, experiments/swap and
# experiments/q8.
#   test.sh [NAME...]    ENGINE=native|vm    default, all nine tests natively
# The four packages share one build here, because the tests use private parts of each. That is
# why these files have a directory of their own and no package.blood. The sources are only read.
# Works in a disposable copy, in the offline box of ../compiler_check, for at most 110 seconds each.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/gpuc-bridge.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
for dir in sm37 experiments/swap experiments/q8; do
  for f in "$root/$dir"/*.blood; do
    case $f in *_tests.blood|*/package.blood|*/main.blood) continue;; esac
    cp "$f" "$work/$(basename "$dir")_$(basename "$f")"
    (cd "$root" && sha256sum "${f#"$root/"}")
  done
done
for f in "$root"/experiments/compiler/*.blood; do case $f in *_tests.blood|*/main.blood|*/package.blood) ;; *) cp "$f" "$work/";; esac; done
cp "$here"/*.blood "$work/"
echo 'Package { name: "gpuc" }' > "$work/package.blood"
[ $# -gt 0 ] || set -- 'bridge pointwise cubins' 'bridge pointwise words' 'bridge bank offsets' 'bridge swap cubin' 'bridge swap drafts' 'bridge swap words' 'bridge q8 cubins' 'bridge q8 drafts' 'bridge q8 words'
status=0
for k in "$@"; do
  rc=0
  out=$(timeout 110 bash "$here/../compiler_check/box.sh" "$work" blood test --engine "${ENGINE:-native}" --show-output -k "$k" 2>&1) || rc=$?
  printf '%s | %s | %s\n' "$k" "$(grep -o 'picked=.*' <<<"$out" | tail -1)" "$(tail -1 <<<"$out")"
  if [ "$rc" != 0 ]; then status=1; cut -c1-600 <<<"$out" | head -30; fi
done
exit $status
