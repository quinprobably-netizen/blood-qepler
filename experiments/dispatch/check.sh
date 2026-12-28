#!/usr/bin/env bash
# The whole offline check, each step inside box.sh.
#   check.sh                 references, tests, bridge, verdicts, one native test that writes the output, comparison
#   check.sh --inputs DIR    then also put what release.sh needs into DIR, which must not exist yet
# MESA=dir names the folder with the unpacked `mesa-22.3.6`, as in reference/run.sh. Without it the comparisons with Mesa's
# own code use the two test files in reference/made, which an earlier run of reference/run.sh wrote.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/dispatch-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{build,reference,made}
if [ -n "${MESA:-}" ]; then
  tree=$(realpath "$MESA")
  echo "== references, no Blood involved"
  "$here/reference/run.sh" "$work/reference"
  for f in "$here"/reference/made/*.blood; do cmp "$f" "$work/reference/$(basename "$f")"; done
else
  echo "== no MESA, so the references are those in reference/made"
  cp "$here"/reference/made/*.blood "$work/reference/"
fi
echo "== Blood tests"
cp "$here"/*.blood "$work"/reference/*.blood "$work/build/"
"$here/box.sh" "$work/build" -- bash -euc 'blood --version; blood check; blood lint'
"$here/test.sh" "$work/reference"
"$here/test.sh" "$work/reference" --bridge
echo "== verdicts of a native test"
"$here/verdicts/emit.sh" "$work/verdicts.tsv"
(cd "$work" && sha256sum --strict --quiet -c "$here/verdicts/verdicts.sha256")
echo "and equal verdicts.sha256"
echo "== output of a native test against the header"
"$here/test.sh" "$work/reference" --emit "$work/made"
if [ -n "${MESA:-}" ]; then
  "$here/box.sh" "$work" "$here/reference" "$tree" "$root/evidence/sm37" -- \
    python3 -IB "$here/reference/layout.py" emitted "$tree/mesa-22.3.6/src/gallium/drivers/nouveau" "$root/evidence/sm37" made
fi
(cd "$work/made" && sha256sum -- *) | LC_ALL=C sort -k 2 > "$work/made.sha256"
cmp "$work/made.sha256" "$here/expected.sha256"
echo "and equal expected.sha256"
if [ "${1:-}" = --inputs ]; then
  mkdir -p "$2"/{dispatch,bridge,verdicts}
  cp "$here"/*.blood "$work"/reference/*.blood "$2/dispatch/"
  "$here/bridge/collect.sh" "$2/bridge"
  cp "$here"/verdicts/verdicts{_tests.blood,.sha256} "$2/verdicts/"
  cp "$here"/{release.sh,expected.sha256} "$2/"
  (cd "$2" && find . -type f ! -name inputs.sha256 -printf '%P\n' | LC_ALL=C sort | xargs sha256sum) > "$work/inputs.sha256"
  cp "$work/inputs.sha256" "$2/"
  echo "inputs for release.sh: $(wc -l < "$2/inputs.sha256") files, $(sha256sum < "$2/inputs.sha256" | cut -c-64)"
fi
if [ -n "${MESA:-}" ]; then echo "PASSED"; else echo "PASSED, with the stored answers of Mesa"; fi
