#!/usr/bin/env bash
# run.sh [CASE...]: run the supervision drill, or some of its cases, in an empty offline sandbox. Events go to stdout, one JSON object per line.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
here=$(cd "$(dirname "$0")" && pwd)
outside=$(readlink /proc/self/ns/{ipc,mnt,net,pid,user})
for fd in /proc/self/fd/*; do  # files that the caller left open
    fd=${fd##*/}
    if ((fd > 2)); then eval "exec $fd>&-"; fi
done
# If any link of timeout, bwrap and PID 1 dies, the kernel ends the ones below it and every dummy.
exec env -i /usr/bin/timeout -k 2 "${LIMIT:-120}" /usr/bin/bwrap \
    --unshare-all --die-with-parent --new-session --as-pid-1 --cap-drop ALL \
    --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib /lib64 --proc /proc --dev /dev "${_k80_nv_mask[@]}" \
    --ro-bind "${DRILL:-$here}" /drill --chdir / \
    /usr/bin/python3 -IBS /drill/drill.py $outside "$@" </dev/null
