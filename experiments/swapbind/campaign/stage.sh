#!/usr/bin/env bash
# Everything that campaign.py, or a machine without patch and awk, needs to build and check this package, in a new directory.
#   stage.sh NEWDIR
# Then, on that machine, inside NEWDIR, without network and devices and with an empty HOME:
#   sha256sum --strict --quiet -c inputs.sha256 && bash experiments/swapbind/steps.sh --release
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd); from=$(dirname "$here"); own=experiments/swapbind
mkdir "$1"
bash "$from/tree.sh" "$1"
cd "$1"
# The one patched file, and what steps.sh and nobody else needs is left out. steps.sh compares the digest of the result.
patch --batch --forward --quiet --fuzz=0 -p1 < $own/fake/fake.patch
rm $own/{fake/fake.patch,tree.sh,borrowed.sha256}
cp "$from/mutants.py" $own/
cp "$here/campaign.py" .
find . -type f ! -name inputs.sha256 -printf '%P\n' | LC_ALL=C sort | xargs sha256sum > inputs.sha256
echo "$(wc -l < inputs.sha256) files, inputs.sha256 is $(sha256sum < inputs.sha256 | cut -d' ' -f1)"
