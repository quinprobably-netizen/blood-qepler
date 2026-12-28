#!/bin/bash
# Build an unchanged copy of the Blood emitter in this folder and check that program. No network, no GPU.
#   native.sh SOURCE_DIR
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd); src=$(realpath "$1")
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-checker-native.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$src"/*.blood "$work/"
cd "$work"; sha256sum ./*.blood > source.sha256
env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent bash -ec '
  export TMPDIR="$PWD" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"; blood --version; blood build sm37.main -o ./emit; sha256sum ./emit'
python3 -IB "$here/check.py" emit ./emit
