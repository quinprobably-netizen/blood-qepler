#!/usr/bin/env bash
# Run the package tests in the VM on a disposable copy. Extra arguments go to `blood test`.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/q8-test.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here"/*.blood "$work/"; cd "$work"
export TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent blood test --engine vm "$@"
