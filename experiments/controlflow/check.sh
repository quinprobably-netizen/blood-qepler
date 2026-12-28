#!/usr/bin/env bash
# The release checks, or with "dev" the development build and then changes.py, in a disposable copy.
#   check.sh [dev [--no-changes]]
# No listings, device, driver or NVIDIA tools.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/flow-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{home,cache,tmp}
"$here/stage.sh" "$work/in"
box=(bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --tmpfs /tmp --bind "$work" "$work" --unshare-net --unshare-pid --unshare-ipc --die-with-parent
  --chdir "$work/in" --setenv HOME "$work/home" --setenv XDG_CACHE_HOME "$work/cache" --setenv TMPDIR "$work/tmp" --setenv PATH "${BLOOD_DIR:-$HOME/.local/blood}:/usr/bin:/bin")
run=(env -u SSH_AUTH_SOCK -u ONLY "${box[@]}")
if [ "${1:-release}" = release ]; then "${run[@]}" bash steps.sh; else
  "${run[@]}" bash steps.sh dev
  [ "${2:-}" = --no-changes ] || "${run[@]}" python3 -IB changes.py
fi
