#!/usr/bin/env bash
# Build the real program and check its command line.
#   check-cli.sh              build, then check
#   check-cli.sh PROGRAM...   check an existing program instead
# References are the checker's 63 ptxas images (one per name length) and the four
# frozen hashes. The program runs without a network and with an empty /dev.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
checker=$(realpath "${CHECKER_DIR:-"$here/../checker"}")
hashes=$(realpath "$here/../evidence/sm37/reference.sha256")
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-cli.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
if [ $# = 0 ]; then
  cp "$here"/*.blood "$work/"
  (cd "$work" && env -u SSH_AUTH_SOCK bwrap --bind / / --dev /dev "${_k80_nv_mask[@]}" --unshare-net --die-with-parent bash -ec '
    export TMPDIR="$PWD" PATH="${BLOOD_DIR:-$HOME/.local/blood}:$PATH"
    blood --version
    blood build sm37.main -o ./emit')
  set -- "$work/emit"
fi
env -u SSH_AUTH_SOCK python3 -IB - "$checker/names" "$hashes" "$@" <<'PY'
import hashlib, re, subprocess, sys
from pathlib import Path

names, hashes, emit = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
box = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-all", "--die-with-parent"]
bad = []


def call(*args, **kw):
    kw.setdefault("stdout", subprocess.PIPE)
    p = subprocess.run([*box, *emit, *args], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, **kw)
    return p.returncode, p.stdout


def expect(what, ok):
    if not ok: bad.append(what)


frozen = {p[1].removesuffix(".cubin"): p[0] for p in map(str.split, hashes.read_text().splitlines())}
expect("four frozen hashes", len(frozen) == 4)
for name, digest in frozen.items():
    sign = "unsigned" if name.startswith("unsigned") else "signed"
    op = "add" if name.endswith("offset") else "mul"
    for args in ([name], [name, sign, op]):
        rc, out = call(*args)
        expect(f"{args}", rc == 0 and hashlib.sha256(out).hexdigest() == digest)

fixtures = sorted(names.glob("*.name"))
expect("63 name fixtures", len(fixtures) == 63)
for path in fixtures:
    signed, add = re.fullmatch(r"\d\d_([01])([01])", path.stem).groups()
    args = [path.read_text(), "signed" if signed == "1" else "unsigned", "add" if add == "1" else "mul"]
    expect(f"{args}", call(*args) == (0, path.with_suffix(".cubin").read_bytes()))

refused = [[], [""], ["unsupported"], ["DEQUANT"], ["dequant "], ["fresh"], ["--help"], ["dequant", "offset"], ["dequant", "signed"],
           ["dequant", "signed", "mul", ""], ["emit", "dequant", "signed", "mul"], ["signed", "mul", "dequant"], ["dequant", "mul", "signed"],
           ["dequant", "Signed", "mul"], ["dequant", "", "mul"], ["dequant", "signed", ""], ["dequant", "signed", "sub"], ["dequant", "signed", "add "]]
refused += [[n, "signed", "mul"] for n in ("", "_", "_param", "A", "a1", "a.b", "a b", "a\n", "é", b"a\xff", "q" * 64, "q" * 5000)]
for args in refused:
    rc, out = call(*args)
    expect(f"refusal of {str(args)[:80]}: status {rc}, {len(out)} bytes", (rc, out) == (2, b""))

with open("/dev/full", "wb") as full:
    expect("status 1 on a full disk", call("dequant", stdout=full)[0] == 1)
    expect("status 2 before any write", call("dequant", "signed", "sub", stdout=full)[0] == 2)

for b in bad: print("FAILED", b)
if bad: raise SystemExit(f"{len(bad)} failures")
print(f"command line passed: 8 frozen calls, {len(fixtures)} names, {len(refused)} refusals, 2 write failures")
PY
