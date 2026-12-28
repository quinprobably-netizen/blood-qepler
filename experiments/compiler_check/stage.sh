#!/usr/bin/env bash
# Write everything steps.sh needs to a new directory and print the hash of its list.
#   stage.sh DIR       SHARE=20 sets the size of the larger differential.
#                      ROOT=DIR is the workspace with the references, the frozen oracles and the
#                      other packages. Default is the workspace this file is in
# The compiler, the bridge tests, q8/seam, q8compile and the tests here come from next to this file.
# Everything is a copy, except oracle_tests.blood, which the frozen oracle.py writes. The hashes of
# NVIDIA's 14 listings and nine Q8 cubins are pinned here, and the files have to give the same. None
# of those files is copied.
set -euo pipefail
export LC_ALL=C
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "${ROOT:-$here/../..}" && pwd)
probe=$root/experiments/swap/reference frozen=$root/experiments/compiler_check/frozen
[ $# = 1 ] && [[ ${SHARE:=20} =~ ^[1-9][0-9]*$ ]]
(cd "$root" && sha256sum --quiet --strict -c "$here/inputs.sha256")
(cd "$frozen" && sha256sum --quiet --strict -c SHA256SUMS)
umask 077
mkdir "$1"
out=$(cd "$1" && pwd)
mkdir -p "$out"/{sm37,large,experiments/{compiler,compiler_bridge,swap,q8/slices}}
cp "$here"/../compiler/*.blood "$frozen"/*.blood "$out/experiments/compiler/"
python3 -I "$frozen/oracle.py" "$root" > "$out/experiments/compiler/oracle_tests.blood"
cp "$here/round3_matcher.blood" "$out/large/"
sed "s/^const SHARE: u64 = 1$/const SHARE: u64 = $SHARE/" "$here/large_tests.blood" > "$out/large/large_tests.blood"
grep -qx "const SHARE: u64 = $SHARE" "$out/large/large_tests.blood"
cp "$here"/../compiler_bridge/*.blood "$out/experiments/compiler_bridge/"
mkdir "$out/experiments/q8/seam" "$out/experiments/q8compile"
cp "$here"/../q8/seam/*.blood "$out/experiments/q8/seam/"
cp "$here"/../q8compile/*.blood "$out/experiments/q8compile/"
cp "$root/experiments/q8/package.blood" "$out/experiments/q8/"
cp "$root"/experiments/q8/slices/{admit,slice}.blood "$out/experiments/q8/slices/"
for dir in sm37 experiments/swap experiments/q8; do
  for f in "$root/$dir"/*.blood; do
    case $f in *_tests.blood|*/package.blood|*/main.blood) ;; *) cp "$f" "$out/$dir/";; esac
  done
done
cp "$here"/{steps.sh,words.sha256,cubins.sha256,facts.tsv,scores.txt,changes.py,changes.tsv} "$out/"
[ "$SHARE" = 20 ] || rm "$out/scores.txt"
words() {
  grep -o '/\* 0x[0-9a-f]\{16\} \*/' "$2" | cut -d' ' -f2 > "$out/words"
  test $(($(wc -l < "$out/words") % 8)) = 0
  printf '%s  %s.words\n' "$(sha256sum < "$out/words" | cut -d' ' -f1)" "$1"
}
{
  for name in dequant offset unsigned_weight unsigned_offset; do words "$name" "$root/evidence/sm37/$name.sass"; done
  words swap "$probe/swap.sass"
  for name in q8_panels2 q8_panels8; do words "$name" "$root/evidence/q8/$name.sass"; done
  for name in 2_3251 2_3328 2_3405 8_333 8_422 8_423 8_512; do words "q8_slice$name" "$root/evidence/q8/q8_slice$name.sass"; done
} | cmp - "$here/words.sha256"
rm "$out/words"
{
  for name in q8_panels2 q8_panels8; do (cd "$root/evidence/q8" && sha256sum "$name.cubin"); done
  for name in 2_3251 2_3328 2_3405 8_333 8_422 8_423 8_512; do (cd "$root/evidence/q8" && sha256sum "q8_slice$name.cubin"); done
} | cmp - "$here/cubins.sha256"
(cd "$out" && find . -type f ! -name inputs.sha256 -printf '%P\n' | sort | xargs sha256sum > inputs.sha256)
chmod -R u+rwX,go= "$out"
sha256sum "$out/inputs.sha256" | cut -d' ' -f1
