#!/usr/bin/env bash
# Compare compile() with ptxas for four operations × names of 1, 7, 15 and 63 letters.
# The PTX comes from evidence/sm37 with only the entry name replaced. No GPU, no network.
#   compare-names.sh [SEED]
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
seed=${1:-20261224}
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-compile.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/refs" "$work/verify"
cp "$here"/*.blood "$work/verify/"
cp "$here"/../evidence/sm37/*.ptx "$work/"
cd "$work"
unset SSH_AUTH_SOCK
python3 -IB - "$seed" <<'PY'
import random, sys
from pathlib import Path
rng = random.Random(int(sys.argv[1]))
used = {"_", "_param"}
for source in ("dequant", "offset", "unsigned_weight", "unsigned_offset"):
    text = Path(source + ".ptx").read_text()
    for length in (1, 7, 15, 63):
        name = "_"
        while name in used:
            name = "".join(rng.choices("abcdefghijklmnopqrstuvwxyz_", k=length))
        used.add(name)
        Path("refs", f"{source}.{name}.ptx").write_text(text.replace(source, name))
PY
podman run --rm --network=none --pull=never --cap-drop=all --security-opt=no-new-privileges \
    -v "$work/refs:/work" -w /work --entrypoint /bin/bash docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 -ec '
  for f in *.ptx; do ptxas -arch=sm_37 "$f" -o "${f%.ptx}.cubin"; done'
export TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent python3 -IB - "$seed" <<'PY'
import sys
from pathlib import Path
from subprocess import run

refs = sorted(Path("refs").glob("*.cubin"))
if len(refs) != 16:
    raise SystemExit(f"expected 16 references, found {len(refs)}")
out, total = ["namespace sm37"], 0
for i, path in enumerate(refs):
    source, name, _ = path.name.split(".")
    data = path.read_bytes()
    total += len(data)
    sign = ".Unsigned" if source.startswith("unsigned") else ".Signed"
    last = ".AddF32" if source.endswith("offset") else ".MulF32"
    out += [f'test "compiled name {i:02d}" {{',
            f'    let want: Vec<u8> = [{",".join(map(str, data))}]',
            f'    let got = compile(Program {{ symbol: "{name}", input: {sign}, steps: [.ScaleF32, {last}] }})?',
            f'    assert got.len() == {len(data)}',
            '    let b = got.view_of()',
            f'    for j in 0..{len(data)} {{ assert b[j] == want[j] }}', '}']
Path("verify/refs_tests.blood").write_text("\n".join(out) + "\n")
p = run(["blood", "test", "--engine", "vm", "-k", "compiled name"], cwd="verify", capture_output=True, text=True)
print(p.stdout.splitlines()[-1][:300])
if p.returncode or "passed=16 " not in p.stdout:
    raise SystemExit(p.stdout[:4000] + p.stderr[:4000])
print(f"compile() matched {len(refs)} ptxas images, {total} bytes, seed {sys.argv[1]}")
PY
