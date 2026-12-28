#!/usr/bin/env bash
# Use only with one private, disposable copy of the test sources.
# The checkout, host home, device files and host Blood caches are absent.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
umask 077
work=$(realpath -e -- "${1:?usage: box.sh WORK COMMAND ...}")
shift
[[ $work == "$HOME"/.cache/tmp/* && -d $work && -O $work && $(stat -c %a "$work") == 700 ]]
state=$(mktemp -d "$work/.host.XXXXXXXX")
trap 'rm -rf -- "$state"' EXIT
mkdir -p "$state"/{home/cache,tmp}
# Linux checks for exactly one byte before handing a crash to a pipe.
# Bash reports core limits in blocks. Preserve an inherited hard zero.
core=1
if [[ $(prlimit --core --noheadings --raw --output HARD) == 0 ]]; then core=0; fi
mask=()
while IFS= read -r -d '' path; do mask+=(--ro-bind /dev/null "$path"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
prlimit --core="$core:$core" env -i PATH=/usr/bin bwrap --clearenv --unshare-all --new-session --die-with-parent \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  "${mask[@]}" --dev /dev --proc /proc --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood \
  --bind "$work" "$work" --bind "$state/tmp" /tmp --chdir "$work" \
  --setenv HOME "$state/home" --setenv XDG_CACHE_HOME "$state/home/cache" --setenv TMPDIR /tmp \
  --setenv PATH /opt/blood:/usr/bin:/bin --setenv LC_ALL C --setenv BLOOD_CC /usr/bin/clang \
  --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv RAYON_NUM_THREADS 2 -- "$@"
