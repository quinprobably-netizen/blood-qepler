#!/usr/bin/env bash
# One job inside an offline box, in a private copy of the staged tree. They are independent.
#   steps.sh main      the compiler alone: check, lint, the whole suite, the release program, its words and its table
#   steps.sh path      compiler, q8 and q8compile as three packages: tests, the program and the nine cubins
#   steps.sh bridge    the emitters of sm37, swap and q8 around the compiler's output, all 14 cubins
#   steps.sh large     the larger runs, against the oracles and an earlier matcher
# What comes out is compared with the pinned words.sha256, cubins.sha256, facts.tsv and scores.txt.
# MODE= gives development tests and ONLY=TEXT some of them, to try the script itself. Both show in
# the last line, so such a run cannot pass for the real one.
# The program is the release build, which keeps the overflow, bounds and assertion checks.
set -euo pipefail
export LC_ALL=C BLOOD_NO_VERDICT_CACHE=1
cd "$(dirname "$0")"
job=${1:?} mode=${MODE---release} root=$PWD
sha256sum --quiet --strict -c inputs.sha256
tests() {  # SECONDS [TEXT]
  local some=(); [ -z "${ONLY:-${2:-}}" ] || some=(-k "${ONLY:-$2}")
  blood test --engine native $mode --timeout "$1" --show-output "${some[@]}" 2>&1 | tee result.log | { grep -Ev '^\(\)$|  pass cases|\) (native|release)$' || true; }
}
counted() { [ -n "${ONLY:-}" ] || grep -Fxq "listed=0 picked=$1 executed=$1 passed=$1 failed=0 skipped=0 refused=0" <(sed 's/^ok //' result.log) || { echo "not $1 tests"; exit 1; }; }
refused() { local rc=0; "$@" > refused || rc=$?; test "$rc" = 2 && test ! -s refused || { echo "accepted: $*"; exit 1; }; }
linted() {  # Two known remarks about large structs in the compiler. Anything else fails.
  blood lint > lint.log 2>&1 || { cat lint.log; exit 1; }
  if grep -vE '^gpuc\.(Inst|Slot): advice lint\[large_copy_struct\]|^ok: lint' lint.log; then echo "unexpected lint result"; exit 1; fi
  echo "lint: the 2 known remarks at most"
}
mkdir run
case $job in
main)
  cp -R experiments/compiler run/main; cd run/main
  blood check; linted
  tests 300; counted 110
  blood build --release gpuc.main -o ./program; sha256sum program
  test "$(wc -l < "$root/words.sha256")" = 14
  while read -r _ file; do ./program section "${file%.words}" > "$file"; done < "$root/words.sha256"
  sha256sum --strict -c "$root/words.sha256"
  ./program facts | cmp - "$root/facts.tsv"
  echo "fact table equal to facts.tsv, $(wc -l < "$root/facts.tsv") lines"
  refused ./program; refused ./program section; refused ./program section other; refused ./program section q8_panels3
  refused ./program draft swap 5; refused ./program draft q8_panels2 11; refused ./program draft q8_panels8 35; refused ./program facts extra
  echo "8 other requests: status 2, no bytes";;
path)
  mkdir -p run/path/experiments/compiler; cp -R experiments/{q8,q8compile} run/path/experiments/
  for f in experiments/compiler/*.blood; do case $f in *_tests.blood) ;; *) cp "$f" run/path/experiments/compiler/;; esac; done
  cd run/path
  echo 'Workspace { members: ["experiments/compiler", "experiments/q8", "experiments/q8compile"] }' > workspace.blood
  blood check; linted
  tests 300; counted 11
  # The consumer gets the public names of both packages and no other.
  for name in q8.lower q8.link q8.unpack gpuc.fixed_bits; do
    printf 'namespace q8compile\n\npriv fn peek() -> u64 { let _ = %s\n    0 }\n' "$name" > experiments/q8compile/peek.blood
    if blood check > peek.log 2>&1; then echo "q8compile can use $name"; exit 1; fi
    grep -oE "rejected unbound_name: $name" peek.log | head -1
  done
  rm experiments/q8compile/peek.blood; blood check
  blood build --release q8compile.main -o ./program; sha256sum program
  mkdir made; test "$(wc -l < "$root/cubins.sha256")" = 9
  while read -r _ file; do ./program image "${file%.cubin}" > "made/$file"; ./program section "${file%.cubin}" > "made/${file%.cubin}.words"; done < "$root/cubins.sha256"
  (cd made && sha256sum --strict -c "$root/cubins.sha256" && grep q8_ "$root/words.sha256" | sha256sum --strict -c -)
  refused ./program; refused ./program image; refused ./program image ""; refused ./program image q8_panels3; refused ./program image Q8_PANELS2
  refused ./program image q8_slice8_845; refused ./program image q8_slice2_512; refused ./program draft q8_panels2; refused ./program image q8_panels2 q8_panels8
  rc=0; ./program image q8_panels2 > /dev/full || rc=$?; test "$rc" = 1
  echo "9 other requests: status 2, no bytes. Full disk: status 1";;
bridge)
  mkdir run/bridge
  for dir in sm37 experiments/swap experiments/q8; do for f in "$dir"/*.blood; do
    case $f in */package.blood) ;; *) cp "$f" "run/bridge/$(basename "$dir")_$(basename "$f")";; esac
  done; done
  for f in experiments/compiler/*.blood; do case $f in *_tests.blood|*/main.blood|*/package.blood) ;; *) cp "$f" run/bridge/;; esac; done
  cp experiments/compiler_bridge/*.blood run/bridge/
  cd run/bridge; echo 'Package { name: "gpuc" }' > package.blood
  tests 300 'bridge '; counted 9;;
large)
  cp -R experiments/compiler run/large; cp large/*.blood run/large/; cd run/large
  tests 600 'large '; counted 35
  # What each test asked and what came out, once each. Nothing here depends on time or on the machine.
  sed -n 's/^SCORE //p' result.log | sort > scores
  echo "$(wc -l < scores) scores, $(cut -d' ' -f1 scores | sort -u | wc -l) names, $(cut -d' ' -f2 scores | sort -u | tr '\n' ' ')"
  [ -n "${ONLY:-}" ] || { cmp scores "$root/scores.txt" || { diff scores "$root/scores.txt" || true; exit 1; }; echo "all 35 scores equal scores.txt"; };;
*) exit 64;;
esac
echo "PASS $job mode=${mode:-dev} tests=${ONLY:-all}"
