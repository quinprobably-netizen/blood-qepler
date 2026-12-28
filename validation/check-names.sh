#!/usr/bin/env bash
# Compare the Blood function directly with the independent checker's 63 cubins.
# Only the test reads reference files. No Python port or GPU driver is involved.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
checker=${CHECKER_DIR:-"$here/../checker"}
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-names.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here"/../sm37/*.blood "$work/"
mkdir "$work/refs"
cp "$checker"/names/*.{name,cubin} "$work/refs/"
cd "$work"
export TMPDIR="$work" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent python3 -IB - <<'PY'
from pathlib import Path
import re
from subprocess import run

fixtures = sorted(Path("refs").glob("*.name"))
if len(fixtures) != 63:
    raise ValueError("expected one entry per symbol length from 1 through 63")
test = ['''namespace sm37

priv fn compare(name: str, signed_byte: bool, add: bool, path: str) needs { std.sys.Fs } {
    let actual = image(name, signed_byte, add)
    let expected = std.sys.Fs.read(path) catch { std.sys.IoError { .. } => { assert false; return } }
    assert actual.len() == expected.len()
    let data = actual.view_of()
    for j in 0..expected.len() { assert data[j] == expected[j] }
}

test "generated image names" {
    provide { std.sys.Host } {''']
total = 0
variants = set()
for length, path in enumerate(fixtures, 1):
    name = path.read_text()
    if len(name) != length or not re.fullmatch("[a-z_]+", name):
        raise ValueError(path)
    flags = re.fullmatch(f"{length:02d}_([01])([01])", path.stem)
    if not flags:
        raise ValueError(path)
    variants.add(flags.groups())
    signed, add = [str(v == "1").lower() for v in flags.groups()]
    cubin = path.with_suffix(".cubin").resolve()
    total += cubin.stat().st_size
    test.append(f'        compare("{name}", {signed}, {add}, "{cubin}")')
if len(variants) != 4:
    raise ValueError("incomplete variant coverage")
test.extend(["    }", "}"])
Path("names_tests.blood").write_text("\n".join(test) + "\n")
run(["blood", "--version"], check=True)
run(["blood", "test", "--engine", "native", "-k", "generated image names"], check=True)
print(f"Native Blood image() matched {len(fixtures)} ptxas images ({total} bytes), lengths 1..63, {len(variants)} variants represented.")
PY
