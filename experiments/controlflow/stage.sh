#!/usr/bin/env bash
# Write the input tree for steps.sh and changes.py to a new directory:  stage.sh DIR
# Only our own files: the package, steps.sh, changes.py and hashes. Of NVIDIA's code there are the digests in seal.blood
# and the instruction encodings in isa.blood, and no words or text of a listing.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source=$here
[ $# = 1 ]
umask 077
mkdir "$1"
out=$(cd "$1" && pwd)
mkdir "$out/controlflow"
cp "$source"/*.blood "$out/controlflow/"
cp "$here/steps.sh" "$here/changes.py" "$here/expected.sha256" "$out/"
cp -R "$here/use" "$here/forge" "$out/"
mv "$out/forge/app/cases" "$out/forge/"   # below app they are out of the way of "blood check" here
(cd "$out" && find . -type f ! -name inputs.sha256 -printf '%P\n' | LC_ALL=C sort | xargs sha256sum > inputs.sha256)
sha256sum "$out/inputs.sha256" | cut -d' ' -f1
