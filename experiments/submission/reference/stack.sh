#!/usr/bin/env bash
# Compare the rows of the tests "stack sizes", "stack share" and "stack limit" with Mesa's own lines. Local only, it needs
# the pinned Mesa files.      stack.sh [--rows]      --rows: print Mesa's
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
tree=$(realpath "${MESA:?name the folder that holds mesa-22.3.6}")
(cd "$tree" && sha256sum --strict --quiet -c "$here/../../dispatch/reference/upstream.sha256")
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/submission-reference.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here/stack.c" "$work/"
nvc0=$tree/mesa-22.3.6/src/gallium/drivers/nouveau/nvc0
sed -n 910,921p "$nvc0/nvc0_screen.c" > "$work/stack.inc"
sed -n 101,102p "$nvc0/nve4_compute.c" > "$work/share.inc"
# The ranges have to begin and end where we think. The second size and mask are the first once more.
head -1 "$work/stack.inc" | grep -qF 'uint64_t size = (lpos + lneg) * 32 + cstack;'
tail -1 "$work/stack.inc" | grep -qF 'size = align(size, 1 << 17);'
head -1 "$work/share.inc" | grep -qF 'PUSH_DATAh(push, screen->tls->size / screen->mp_count);'
tail -1 "$work/share.inc" | grep -qF 'PUSH_DATA (push, (screen->tls->size / screen->mp_count) & ~0x7fff);'
sed -n 106,107p "$nvc0/nve4_compute.c" | sed 's/^ *//' | cmp - <(sed 's/^ *//' "$work/share.inc")
"$here/../box.sh" "$work" -- bash -euc '
  cc -std=gnu11 -Wall -Werror stack.c -o stack
  ./stack sizes 0 0 0x800 13  0 0 0x800 1  0x10 0 0x800 13  0 0x10 0x800 13  0x7fb0 0 0x800 13  0x20 0x30 0 3  0 0 0x200 1  0 0 0x201 5  0x100 0x200 0x1000 16 > sizes
  ./stack share 16 > share
  ./stack limit 0 0 0xfffff  0 0 0x100000  0x7fb0 0 0x9ff  0x7fb0 0 0xa00  0x7ff0 0 0x1ff  0x4000 0x4000 0  0xffffff 0xffffff 0xffffff > limit
'
if [ "${1:-}" = --rows ]; then tail -n +1 "$work"/{sizes,share,limit}; exit; fi
plain() { tr -d '][(),' | sed 's/u32//g; s/u64//g; s/^ *//; s/ *$//'; }
ours=$here/../plan_tests.blood
sed -n '/^    for (low, high, calls, units, each, total) in \[$/,/^    \] {$/p' "$ours" | grep -oE '\(0x[^)]*\)' | plain | diff "$work/sizes" -
sed -n '/^    let rows = \[$/,/^    \]$/p' "$ours" | grep -oE '\[0x[^]]*\]' | plain | diff "$work/share" -
sed -n '/^    for (low, high, calls, fits) in \[$/,/^    \] {$/p' "$ours" | grep -oE '\(0x[^)]*\)' | plain | diff "$work/limit" -
echo "$(grep -c '' "$work/sizes") stack sizes, $(grep -c '' "$work/share") rows of shares and $(grep -c '' "$work/limit") limits equal Mesa's"
