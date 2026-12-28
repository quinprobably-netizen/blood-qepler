#!/usr/bin/env bash
# The oracle runs separately. The Blood image writer receives no PTX or cubin.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-oracle.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/verify"
cp "$here"/*.blood "$work/verify/"
cp "$here"/../evidence/sm37/{*.ptx,reference.sha256} "$work/"
cd "$work"
unset SSH_AUTH_SOCK
podman run --rm --network=none --pull=never --cap-drop=all --security-opt=no-new-privileges \
    -v "$work:/work" -w /work --entrypoint /bin/bash docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 -ec '
  ptxas --version
  for f in *.ptx; do ptxas -arch=sm_37 "$f" -o "${f%.ptx}.cubin"; done
  sha256sum -c reference.sha256'
export TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent python3 -IB - <<'PY'
from pathlib import Path
from subprocess import run

cases = ["dequant", "offset", "unsigned_weight", "unsigned_offset"]
with open("verify/bytes_tests.blood", "w") as f:
    print('namespace sm37\n\ntest "compare full images" {', file=f)
    for i, name in enumerate(cases):
        expected = Path(name + ".cubin").read_bytes()
        signed = str("unsigned" not in name).lower()
        add = str("offset" in name).lower()
        numbers = ",".join(map(str, expected))
        print(f'    let b{i} = image("{name}", {signed}, {add})', file=f)
        print(f'    assert b{i}.len() == {len(expected)}', file=f)
        print(f'    let expected{i}: Vec<u8> = [{numbers}]', file=f)
        print(f'    for j in 0..{len(expected)} {{ assert b{i}.view_of()[j] == expected{i}[j] }}', file=f)
    print("}", file=f)
run(["blood", "--version"], check=True)
run(["blood", "test", "--engine", "vm", "-k", "compare full images"], cwd="verify", check=True)
print("Matched all bytes in " + ", ".join(cases))
PY
