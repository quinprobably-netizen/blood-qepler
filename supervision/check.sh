#!/usr/bin/env bash
# check.sh [guard|drill [TEST...]]: test the guard and the drill offline, in a PID namespace of their own and without write access.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
here=$(cd "$(dirname "$0")" && pwd)
tests() {
    env -u SSH_AUTH_SOCK timeout -k 2 300 bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --unshare-net --unshare-ipc --unshare-pid \
        --die-with-parent python3 -IB "$here/test_$1.py" "${@:2}" </dev/null
}
if (($#)); then
    tests "$@"
else
    tests guard
    tests drill
fi
