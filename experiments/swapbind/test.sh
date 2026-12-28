#!/usr/bin/env bash
# Run steps.sh in a sandbox: no network, home directory, device or NVIDIA library, and limits on memory and time.
#   test.sh DIR              development build
#   test.sh DIR --release    optimized
#   test.sh DIR --judge NAME...   only the programs and these groups of judge.py
#   test.sh DIR CMD...       one command in the prepared tree, such as blood lint
# DIR has to be new and below ~/.cache/tmp. It holds everything a run leaves. Nothing is deleted.
# MIB=1024 for each process and LIMIT=300 seconds by default. 512 MiB was too little for the probe. SRC as in tree.sh.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
umask 077
here=$(cd "$(dirname "$0")" && pwd)
case $(realpath -m -- "$1") in "$(realpath "$HOME/.cache/tmp")"/*) ;; *) echo "$1 is not below ~/.cache/tmp" >&2; exit 64 ;; esac
mkdir -- "$1"; work=$(realpath "$1"); shift
mkdir "$work"/{home,tmp,tree}
"$here/tree.sh" "$work/tree"
# Every file of the installed driver becomes empty. steps.sh looks for itself whether one was missed.
mask=()
while IFS= read -r -d '' path; do mask+=(--ro-bind /dev/null "$path"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local -type f \( -iname 'lib*nvidia*' -o -name 'libcuda*' -o -name 'libnvcuvid*' \
    -o -name 'libnvoptix*' -o -name 'nvidia-*' -o -name nvcc -o -name ptxas \) -print0 2>/dev/null)
# Exactly one byte keeps a crash away from the core dump collector. A hard zero stays.
core=1; [ "$(prlimit --core --noheadings --raw --output HARD)" != 0 ] || core=0
timeout -k 5 "${LIMIT:-300}" prlimit --data=$((${MIB:-1024} << 20)) --core=$core:$core env -i PATH=/usr/bin bwrap --unshare-all --new-session \
  --die-with-parent --cap-drop ALL --clearenv --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 \
  "${mask[@]}" --dev /dev --proc /proc --tmpfs /tmp --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" /work --chdir /work/tree \
  --setenv PATH /opt/blood:/usr/bin --setenv HOME /work/home --setenv XDG_CACHE_HOME /work/home/cache --setenv TMPDIR /work/tmp \
  --setenv LC_ALL C --setenv BLOOD_CC /usr/bin/clang --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv RAYON_NUM_THREADS 2 \
  bash experiments/swapbind/steps.sh "$@"
