#!/usr/bin/env bash
# Put everything release.sh needs into DIR, which must not exist yet. dispatch/ and sm37/ come unchanged
# from their own folders, checked by digest. SRC=dir takes another copy of the sources here.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
(cd "$root" && sha256sum --strict --quiet -c "$here/frozen.sha256")
mkdir "$1" "$1"/{dispatch,sm37,submission}
for f in package address limits descriptor methods pointwise main; do cp "$root/experiments/dispatch/$f.blood" "$1/dispatch/"; done
for f in code image program; do cp "$root/sm37/$f.blood" "$1/sm37/"; done
cp "$root/experiments/dispatch/expected.sha256" "$1/dispatch.sha256"
printf 'Package { name: "sm37" }\n' > "$1/sm37/package.blood"
printf 'Workspace { members: ["dispatch", "sm37", "submission"] }\n' > "$1/workspace.blood"
cp "${SRC:-$here}"/*.blood "$1/submission/"
cp "$here"/{release.sh,expected.sha256,parts.sha256} "$1/"
(cd "$1" && find . -type f ! -name inputs.sha256 -printf '%P\n' | LC_ALL=C sort | xargs sha256sum > inputs.sha256)
