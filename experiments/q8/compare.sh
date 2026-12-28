#!/usr/bin/env bash
# Compare panels_image() with ptxas, every byte, in Blood's VM. No native build, GPU or network.
#   compare.sh [REFERENCES]    REFERENCES is a directory filled by oracle/references.sh
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/q8-compare.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
refs=${1:-$work/refs}
if [ $# = 0 ]; then mkdir "$refs"; "$here/oracle/references.sh" "$refs"; fi
mkdir "$work/q8"; cp "$here"/*.blood "$work/q8/"; cp "$refs"/q8_panels{2,8}.cubin "$work/"
cd "$work"; export TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent python3 -IB - <<'PY'
from pathlib import Path
from subprocess import run
out = ["namespace q8"]
for n in (2, 8):
    b = Path(f"q8_panels{n}.cubin").read_bytes()
    out.append(f'test "panel bytes {n}" {{\n    let want: Vec<u8> = [{",".join(map(str, b))}]\n    let got = panels_image({n})?\n'
               f'    assert got.len() == {len(b)}\n    let b = got.view_of()\n    for j in 0..{len(b)} {{ assert b[j] == want[j] }}\n}}')
Path("q8/bytes_tests.blood").write_text("\n".join(out) + "\n")
p = run(["blood", "test", "--engine", "vm", "-k", "panel bytes"], cwd="q8", capture_output=True, text=True)
print(p.stdout.strip()[-1500:]); print(p.stderr.strip()[-1500:])
if p.returncode or "passed=2 failed=0" not in p.stdout: raise SystemExit("panels_image does not match ptxas")
print("panels_image() equals ptxas 11.4.3 byte for byte, 2 and 8 panels")
PY
