#!/usr/bin/env bash
# Only the recorder is linked. No driver header, library or device needed.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-recorder.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here"/../launch.blood "$here"/*.{blood,c} "$work/"
bash "$here/../box.sh" "$work" bash -ec '
  blood --version
  blood test --engine native -k "native argument recorder"
  blood check
  blood lint
'
