#!/usr/bin/env bash
# Offline host build and comparison. Does not need a CUDA toolkit or driver.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here"/*.blood "$work/"
cp "$here"/../evidence/sm37/reference.sha256 "$work/"
cd "$work"
env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent bash -ec '
  export TMPDIR="$PWD" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
  blood --version
  blood check
  blood lint
  blood test
  blood build sm37.main -o ./emit
  for name in dequant offset unsigned_weight unsigned_offset; do
    ./emit "$name" > "$name.cubin"
  done
  sha256sum -c reference.sha256
  rc=0
  ./emit unsupported > invalid || rc=$?
  test "$rc" = 2 && test ! -s invalid || exit 1
  echo "Unsupported kernel rejected with status 2 and no bytes"
'
