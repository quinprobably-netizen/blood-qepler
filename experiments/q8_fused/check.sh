#!/usr/bin/env bash
# Offline host computations.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
umask 077
cd "$(dirname "$0")/../.."
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-fused-host.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/tmp"
mask=()
while IFS= read -r -d '' library; do mask+=(--ro-bind /dev/null "$library");done < <(find /usr/lib -type f \( -iname '*nvidia*.so*' -o -iname 'libcuda*' -o -iname 'libnvcuvid*' -o -iname 'libnvoptix*' -o -iname 'libnvrtc*' -o -iname 'libnvjit*' -o -iname 'libnvrm*' \) -print0)
env -i PATH=/usr/bin timeout -k 4 110 bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL \
    --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
    "${mask[@]}" --dev /dev "${_k80_nv_mask[@]}" --proc /proc --bind "$work" /work --chdir /work \
    --ro-bind "$PWD/experiments/q8_fused" /lab/experiments/q8_fused --ro-bind "$PWD/validation/panels.py" /lab/validation/panels.py \
    --setenv LC_ALL C --setenv HOME /work --setenv TMPDIR /work/tmp --setenv PATH /usr/bin \
    bash -euc '
        src=/lab/experiments/q8_fused
        python3 -IBS "$src/test_oracle.py" >&2
        python3 -IBS "$src/test_vectors.py" >&2
        python3 -IBS "$src/compare_arithmetic.py" >&2
        cc -std=c17 -O2 -Wall -Wextra -Werror -ffp-contract=off -fno-fast-math \
           -fexcess-precision=standard "$src/scalar.c" -lm -o scalar
        sha256sum scalar >&2
        python3 -IBS "$src/validate_host.py" ./scalar
    '
