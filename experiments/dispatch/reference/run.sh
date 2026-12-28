#!/usr/bin/env bash
# Build both references from hash-checked Mesa 22.3.6 and compare them with each other. Usage: run.sh OUT_DIR
# OUT_DIR gets vectors_tests.blood and launches_tests.blood. Nothing is fetched and no Blood is involved.
# MESA=dir names the folder with the unpacked `mesa-22.3.6`. validation/dispatch/mesa.py takes the 17 files out of its archive.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
out=$(realpath "$1")
tree=$(realpath "${MESA:?name the folder that holds mesa-22.3.6}")
(cd "$tree" && sha256sum --strict --quiet -c "$here/upstream.sha256")
(cd "$root" && sha256sum --strict --quiet -c "$here/inputs.sha256")
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/dispatch-reference.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
"$here/../box.sh" "$work" "$here" "$tree" "$root/evidence/sm37" -- bash -euc '
    PATH=/usr/bin
    "$1/cut.sh" "$2" .
    gcc -std=gnu11 -O1 -Wall -Wno-unused-function -I"$1/shim" -I. -I"$2/nvc0" -I"$2" -o upstream "$1/upstream.c"
    python3 -IB "$1/layout.py" facts "$2" "$3"
    python3 -IB "$1/layout.py" requests > requests
    ./upstream < requests > answers
    python3 -IB "$1/layout.py" vectors "$2" "$3" requests answers vectors_tests.blood
    python3 -IB "$1/layout.py" more "$2" "$3" > more
    ./upstream < more > more-answers
    python3 -IB "$1/layout.py" launches "$2" "$3" more more-answers launches_tests.blood
  ' _ "$here" "$tree/mesa-22.3.6/src/gallium/drivers/nouveau" "$root/evidence/sm37"
cp "$work"/{vectors,launches}_tests.blood "$out/"
