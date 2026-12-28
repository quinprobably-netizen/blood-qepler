#!/usr/bin/env bash
# CPU only. From the workspace, pass the two directories of Blood-emitted PTX, narrow then wide.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
umask 077
[[ $# == 2 ]] || exit 64
src=$(cd "$(dirname "$0")" && pwd -P)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-fused-trace.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/tmp"
mask=()
while IFS= read -r -d '' library; do mask+=(--ro-bind /dev/null "$library");done < <(find /usr/lib -type f \( -iname '*nvidia*.so*' -o -iname 'libcuda*' -o -iname 'libnvcuvid*' -o -iname 'libnvoptix*' -o -iname 'libnvrtc*' -o -iname 'libnvjit*' -o -iname 'libnvrm*' \) -print0)
for entry in q8_fused2 q8_fused8;do
    mask+=(--ro-bind "$(realpath -e "$1/$entry.ptx")" "/narrow/$entry.ptx")
    mask+=(--ro-bind "$(realpath -e "$2/$entry.ptx")" "/wide/$entry.ptx")
done
for name in scalar.c tape.c validate_host.py validate_ptx.py ptx_check.py oracle.py vectors.py test_ptx.py;do
    mask+=(--ro-bind "$src/$name" "/lab/experiments/q8_fused/$name")
done
env -i PATH=/usr/bin timeout -k 5 125 bwrap --clearenv --unshare-all --die-with-parent --new-session --cap-drop ALL \
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
    "${mask[@]}" --dev /dev "${_k80_nv_mask[@]}" --proc /proc --bind "$work" /work --chdir /work \
    --ro-bind "$src/../../validation/panels.py" /lab/validation/panels.py \
    --setenv LC_ALL C --setenv HOME /work --setenv TMPDIR /work/tmp --setenv PATH /usr/bin \
    bash -euc '
        src=/lab/experiments/q8_fused
        for dir in /narrow /wide;do
            FUSED_PTX=$dir python3 -IBS "$src/test_ptx.py" -v >&2
        done
        for file in scalar tape;do
            cc -std=c17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math \
              -fexcess-precision=standard "$src/$file.c" -lm -o "$file"
            sha256sum "$file" >&2
        done
        python3 -IBS "$src/validate_ptx.py" ./scalar ./tape /narrow /wide
    '
