#!/usr/bin/env bash
# Put the bridge tests and the sources they compare with into DIR, next to the dispatch sources. Usage: collect.sh DIR
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
cp "$here/bridge_tests.blood" "$1/"
for f in code image program; do cp "$root/sm37/$f.blood" "$1/other_$f.blood"; done
cp "$root/runtime/launch.blood" "$1/other_launch.blood"
