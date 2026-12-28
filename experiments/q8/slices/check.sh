#!/usr/bin/env bash
# The offline check of the seven slices. ptxas runs in the pinned container, everything else without a network.
#   check.sh                    small, at most 1 GB: VM tests, one native test that writes the images, both verifiers
#   check.sh --release [KEEP]   also the optimized tests and program
# KEEP is a new directory for the images and hashes of the optimized program. No GPU, driver or live service.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
release=; if [ "${1:-}" = --release ]; then release=1; shift; fi
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/q8-slices-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{refs,small,native,build/slices}
box() {   # MEMORY CMD...
  local memory=$1; shift
  env -u SSH_AUTH_SOCK TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH" systemd-run --user --scope -q -p MemoryMax="$memory" -p MemorySwapMax=0 \
    bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --bind "$work" "$work" --unshare-net --die-with-parent --chdir "$work/build" "$@"
}
cp "$here"/../*.blood "$work/build/"; cp "$here"/*.blood "$work/build/slices/"
(cd "$work/build" && sha256sum ./*.blood slices/*.blood) > "$work/native/source.sha256"

echo "== NVIDIA references, no Blood involved"
"$here/reference/references.sh" "$work/refs"
echo "== Blood: check, lint, VM tests, every byte against ptxas"
box 1000M bash -ec '
  blood --version; blood check
  # Nothing launches yet, so nothing calls the launch checks. Any other finding fails.
  blood lint > lint.txt 2>&1 || true
  if grep -vE "^q8\.(admit|blocks|plan|plan_slice): warning lint\[unwired_export\]" lint.txt || test "$(wc -l < lint.txt)" != 4; then
    echo "unexpected lint result"; exit 1
  fi
  echo "lint: the 4 expected findings, no others"'
"$here/test.sh" --refs "$work/refs"
"$here/test.sh" --emit "$work/small"
made=$work/small
if [ -n "$release" ]; then
  echo "== optimized tests and program"
  box 1500M bash -ec '
    blood test --engine native --release
    blood build q8.slices.main -o ./emit
    for s in 2_3251 2_3328 2_3405 8_333 8_422 8_423 8_512; do ./emit "q8_slice$s" > "../native/q8_slice$s.cubin"; done
    refused() { rc=0; ./emit "$@" > refused || rc=$?; test "$rc" = 2 && test ! -s refused || { echo "accepted: $*"; exit 1; }; }
    refused; refused ""; refused q8_panels2; refused q8_slice8_845; refused q8_slice2_512; refused q8_slice8_512 q8_slice8_333
    rc=0; ./emit q8_slice8_512 > /dev/full || rc=$?; test "$rc" = 1
    echo "6 other requests: status 2, no bytes. Full disk: status 1"
    sha256sum ./emit | tee ../native/emit.sha256'
  made=$work/native
fi
echo "== emitted images, decoded and run on closed-up slices"
box 1000M python3 -IB "$here/verify.py" images "$made"
echo "== can that fail?"
box 1000M python3 -IB "$here/verify.py" mutants "$made" > "$work/mutants.log" || { grep BAD "$work/mutants.log"; exit 1; }
tail -1 "$work/mutants.log"; rm -f "$made/damaged.cubin"
(cd "$made" && sha256sum q8_slice*.cubin)
if [ $# = 1 ]; then mkdir "$1"; cp "$made"/*.cubin "$work"/native/*.sha256 "$work/mutants.log" "$1/"; fi
if [ -n "$release" ]; then echo "PASSED, with the optimized program"; else echo "PASSED, small check"; fi
