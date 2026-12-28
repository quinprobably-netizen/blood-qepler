#!/usr/bin/env bash
# Run steps.sh in a sandbox: no network, home directory, device, NVIDIA library or NVIDIA program, and a limit on memory
# and time.
#   test.sh DIR              everything. Set MIB=2900: the check and lint of the whole tree need more than the default
#   test.sh DIR CMD...       one command in the tree, e.g. blood test experiments/q8bind/bind/run_tests.blood -k cuts
# DIR is made here and holds everything a run leaves. Nothing is deleted.
# MIB=510 and LIMIT=110 seconds by default. CPUS=0 keeps the compiler to one processor, which also halves its memory.
# SRC and Q8 as in tree.sh.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
umask 077
here=$(cd "$(dirname "$0")" && pwd)
mkdir -- "$1"; work=$(realpath "$1"); shift
mkdir "$work"/{home,cache,tmp,tree}
"$here/tree.sh" "$work/tree"
cp "$here/cap.py" "$work/"
mask=()
while IFS= read -r file; do mask+=(--ro-bind /dev/null "$file"); done < <(
  find /usr/bin /usr/lib /usr/lib64 /usr/lib32 /usr/local/lib -maxdepth 4 -type f \( -iname '*nvidia*' -o -name 'libcuda*' -o -name 'libnvcuvid*' -o -name nvcc -o -name ptxas -o -name nvptx-arch \) \
    -not -path '/usr/lib/modules/*' -not -path '/usr/lib/firmware/*' 2>/dev/null)
for dir in /usr/lib/modules /usr/lib/firmware /usr/lib/nvidia; do if [ -d $dir ]; then mask+=(--tmpfs $dir); fi; done
ulimit -c 0
env -u SSH_AUTH_SOCK bwrap --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 "${mask[@]}" \
  --unshare-all --new-session --die-with-parent --cap-drop ALL --dev /dev --proc /proc --tmpfs /tmp --clearenv \
  --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" /work --chdir /work/tree \
  --setenv PATH /opt/blood:/usr/bin --setenv HOME /work/home --setenv XDG_CACHE_HOME /work/cache --setenv TMPDIR /work/tmp \
  --setenv BLOOD_CC /usr/bin/clang --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv RAYON_NUM_THREADS 1 --setenv LC_ALL C \
  timeout "${LIMIT:-110}" python3 -IB /work/cap.py "${MIB:-510}" taskset -c "${CPUS:-0}" experiments/q8bind/steps.sh "$@"
