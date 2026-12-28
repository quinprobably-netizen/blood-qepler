#!/usr/bin/env bash
# Launch one planned call into the recorder, natively. No driver header, library or device is needed.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/swap-recorder.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
# The launch sources and all their tests. This directory has its own package.blood, so that one goes last.
cp "$here"/../*.blood "$work/"
cp "$here"/*.{blood,c} "$work/"
mkdir "$work/home"
bwrap --clearenv --unshare-all --new-session --die-with-parent --ro-bind /usr /usr --symlink usr/bin /bin \
  --symlink usr/lib /lib --symlink usr/lib /lib64 --dev /dev "${_k80_nv_mask[@]}" --proc /proc --tmpfs /tmp \
  --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" "$work" --chdir "$work" \
  --setenv PATH /opt/blood:/usr/bin --setenv LC_ALL C --setenv HOME "$work/home" --setenv BLOOD_CC /usr/bin/clang bash -ec '
  blood --version
  blood test --engine native -k "swap recorder"
  blood check
  blood lint
'
