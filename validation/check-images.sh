#!/usr/bin/env bash
# Independent negative controls on the same frozen images as sm37/check.sh.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
here=$(cd "$(dirname "$0")" && pwd)
checker=${CHECKER_DIR:-"$here/../checker"}
(cd "$checker/refs" && sha256sum -c "$here/../evidence/sm37/reference.sha256")
cd "$checker"
env -u SSH_AUTH_SOCK bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --unshare-net --die-with-parent \
    python3 -IB - <<'PY'
import hashlib
import sys
from pathlib import Path
sys.path.insert(0, ".")
import check

print("Checker SHA256", hashlib.sha256(Path("check.py").read_bytes()).hexdigest())
for name in check.VARIANTS:
    image = check.reference(name)
    check.check(image, name, name)
    n = 0
    for title, damaged, expected in check.damage(image, name):
        try:
            check.check(damaged, name, name)
        except check.Bad as e:
            if e.rule != expected:
                raise AssertionError((title, e.rule, expected)) from e
            n += 1
        else:
            raise AssertionError(title)
    if n < 40:
        raise AssertionError("mutation coverage reduced")
    print(name, "valid, rejected", n, "targeted corruptions for the predicted reasons")
PY
