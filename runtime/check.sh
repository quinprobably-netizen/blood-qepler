#!/usr/bin/env bash
# Check the launch planner and the session against a fake driver. No libcuda,
# no device, no network.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/sm37-launch.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "$here"/*.blood "$work/"
bash "$here/box.sh" "$work" bash -ec '
  blood --version
  blood test --engine vm -k "launch layout"
  blood test --engine vm -k "driver unwind"
  # The loop in run. Its fake sits behind a lock, which the VM refuses.
  blood test --engine native -k "driver service"
  blood check
  blood lint
'
