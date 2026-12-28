#!/usr/bin/env bash
# Package tests with the slices, in the VM, on a disposable copy. No GPU or network, at most 1 GB.
#   test.sh [--refs DIR] [--emit DIR] [blood test options]
# --refs  cubins of reference/references.sh. Every emitted byte is compared with them
# --emit  run one native test instead, which writes the seven images there for verify.py. The VM cannot write files
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/q8-slices-test.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/slices"; cp "$here"/../*.blood "$work/"; cp "$here"/*.blood "$work/slices/"
if [ "${1:-}" = --refs ]; then
  refs=$(realpath "$2"); shift 2
  (cd "$refs" && sha256sum -c --quiet "$here/reference/reference.sha256")
  python3 -IB - "$refs" > "$work/slices/bytes_tests.blood" <<'PY'
import sys
from pathlib import Path
print("namespace q8")
for count, start, fours in ((2, 0, 3328), (2, 3328, 3328), (2, 0, 3405), (2, 3405, 3251), (8, 0, 512), (8, 512, 333), (8, 0, 423), (8, 423, 422)):
    b = Path(sys.argv[1], f"q8_slice{count}_{fours}.cubin").read_bytes()
    print(f'test "slice bytes {count} {start} {fours}" {{\n    let want: Vec<u8> = [{",".join(map(str, b))}]\n'
          f"    assert slice_image(Slice {{ count: {count}, from: {start}, fours: {fours} }})?.view_of() == want.view_of()\n}}")
PY
fi
if [ "${1:-}" = --emit ]; then
  out=$(realpath "$2"); shift 2
  cat > "$work/slices/emit_tests.blood" <<'BLOOD'
namespace q8

test "slice files" {
    provide { std.sys.Host } {
        for (count, first) in [(2u32, 3328u32), (2, 3405), (8, 512), (8, 423)] {
            for s in cut(count, first)? { std.sys.Fs.write("made/${slice_symbol(s)?}.cubin", slice_image(s)?.into_vec())? }
        }
    }
}
BLOOD
  mkdir "$work/made"
  set -- --engine native -k "slice files"
else
  set -- --engine vm "$@"
fi
env -u SSH_AUTH_SOCK TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH" \
  systemd-run --user --scope -q -p MemoryMax=1000M -p MemorySwapMax=0 \
  bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --bind "$work" "$work" --unshare-net --die-with-parent --chdir "$work" \
  blood test "$@"
if [ -n "${out:-}" ]; then cp "$work"/made/*.cubin "$out/"; fi
