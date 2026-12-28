#!/usr/bin/env bash
# Run one command on a disposable folder: no network, no device nodes, at most 512 MB and two minutes.
# The root is read-only and holds /usr, Blood and what BIND names. Home and caches are empty and go away.
#   box.sh WORK [BIND...] -- COMMAND...     BIND is a folder the command may read at its own path
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
work=$(realpath -e -- "$1"); shift
[[ $work == "$HOME"/.cache/tmp/* && -d $work && -O $work ]] || { echo "box.sh: $work is not a private scratch folder" >&2; exit 64; }
binds=()
while [ "$1" != -- ]; do binds+=(--ro-bind "$(realpath -e -- "$1")" "$(realpath -e -- "$1")"); shift; done
shift
state=$(mktemp -d "$work/.box.XXXXXXXX")
trap 'rm -rf -- "$state"' EXIT
mkdir "$state"/{home,cache,tmp}
systemd-run --user --scope -q -p MemoryMax=512M -p MemorySwapMax=0 timeout -k 5 120 \
  bwrap --clearenv --unshare-all --new-session --die-with-parent \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood \
  --dev /dev "${_k80_nv_mask[@]}" --proc /proc --tmpfs /run "${binds[@]}" --bind "$work" "$work" --bind "$state/tmp" /tmp --chdir "$work" \
  --setenv HOME "$state/home" --setenv XDG_CACHE_HOME "$state/cache" --setenv TMPDIR /tmp --setenv LC_ALL C \
  --setenv PATH /opt/blood:/usr/bin "$@"
