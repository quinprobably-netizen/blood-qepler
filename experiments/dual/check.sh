#!/usr/bin/env bash
# Check, lint and test the two-die coordinator against its fake driver.
#   check.sh              everything, on a disposable copy
#   check.sh COMMAND...   run COMMAND in that copy instead. SRC=dir copies another directory
#
# Whatever runs here has no network, SSH agent or device nodes, a read-only root, and every installed
# NVIDIA library masked. The package declares no foreign symbols, so there is no driver to reach anyway.
# Home, cache and store start empty each time: Blood 0.0.19 can return the binary of another source when
# two builds share a cache.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-dual.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work"/{dual,tmp,home/.cache}
cp "${SRC:-$here}"/*.blood "$work/dual/"
if [ $# = 0 ]; then
  set -- bash -ec '
    python3 -IB "$1/experiments/dual/golden.py" "$1" | cmp - golden_tests.blood
    blood --version
    blood check
    blood lint
    blood test --engine native --timeout 60
  ' check "$root"
fi
mask=()
while IFS= read -r library; do mask+=(--ro-bind /dev/null "$library"); done < <(
  find /usr/lib /usr/lib64 /usr/lib32 /usr/local/lib /opt -maxdepth 4 -type f \
    \( -name 'libcuda.so*' -o -name 'libnvidia*.so*' \) 2>/dev/null)
env -u SSH_AUTH_SOCK -u BLOOD_DB bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --tmpfs /tmp --tmpfs /run \
  "${mask[@]}" --bind "$work" "$work" \
  --unshare-net --unshare-ipc --unshare-pid --die-with-parent --new-session --chdir "$work/dual" \
  --setenv HOME "$work/home" --setenv XDG_CACHE_HOME "$work/home/.cache" --setenv TMPDIR "$work/tmp" \
  --setenv BLOOD_CC /usr/bin/clang --setenv BLOOD_NO_VERDICT_CACHE 1 \
  --setenv PATH "${BLOOD_DIR:-$HOME/.local/blood}:/usr/bin" "$@"
