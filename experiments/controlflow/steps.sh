#!/usr/bin/env bash
# The release checks of the control-flow package, inside the staged tree. Offline, no listings needed.
# "steps.sh dev" gives a development build and ONLY=TEXT some tests, to try the script itself. Both show in
# the last line, so such a run cannot pass for the real one.
set -euo pipefail
cd "$(dirname "$0")"
mode=--${1:-release}
sha256sum --quiet --strict -c inputs.sha256
mkdir run
cp -R controlflow run/main
cd run/main
blood check
blood lint
blood test --engine native "$mode" --timeout 180 ${ONLY:+-k "$ONLY"} 2>&1 | tee result.log
[ -n "${ONLY:-}" ] || grep -Eq "executed=129 passed=129 failed=0 skipped=0 refused=0" result.log
blood build "$mode" flow.main -o ./program
sha256sum program
# Our own programs, word for word as they ran in a separate interpreter. Stores are now listed by address.
./program emit short-sum > short-sum.txt
for run in "1 60 1" "1000 60 3" "5000 40 5" "9000 30 8"; do ./program sample $run > "sample-${run##* }.txt"; done
sha256sum --strict -c ../../expected.sha256
for bad in '' emit 'emit other' 'sample 1 2' 'sample 1 x 2' 'flips 0 1' 'flips 1 1 x' 'other x'; do
  rc=0
  ./program $bad > refused 2> why || rc=$?
  test "$rc" = 2 && test ! -s refused || { echo "accepted: $bad"; exit 1; }
done
rc=0
./program prove /nowhere > refused 2> why || rc=$?
test "$rc" = 1 && test ! -s refused
# A file without a kernel shows nothing, and must not look as if it did.
: > empty
for bad in 'prove empty' 'flips 0 1 empty' 'match empty' 'blocks empty' 'seal empty'; do
  rc=0
  ./program $bad > refused 2> why || rc=$?
  test "$rc" = 2 && test ! -s refused || { echo "accepted: $bad"; exit 1; }
done
# The package from outside, by small ones that depend on it.
cd ../..
for small in use forge; do
  cp -R "$small" "run/$small"
  mkdir "run/$small/flow"
  for f in controlflow/*.blood; do case $f in *_tests.blood) ;; *) cp "$f" "run/$small/flow/";; esac; done
done
(cd run/use && blood test app --engine native "$mode" --timeout 180 2>&1 | tee result.log)
grep -Eq "executed=2 passed=2 failed=0 skipped=0 refused=0" run/use/result.log
# Nobody outside may put control words around code, or make or change a proof, a draft or a sealed section. Each of these
# tries one of that in a marked line. It must not even build, for the reason in its third line, there and nowhere else.
outside() { (cd run/forge && blood test app --engine native "$mode" --timeout 180) > run/forge/result.log 2>&1; }
wrong() { cat run/forge/result.log; echo "$1: $try"; exit 1; }
tried=0
for try in forge/cases/*.blood; do
  why=$(sed -n '3s,^// refused: ,,p' "$try") at=$(grep -n '// here$' "$try" | cut -d: -f1)
  test -n "$why" && test "$(wc -w <<< "$at")" = 1
  cp "$try" run/forge/app/forge_tests.blood
  if outside; then wrong "builds"; fi
  test "$(grep -c '^refused ' run/forge/result.log)" = 1 || wrong "more than one reason"
  grep '^refused ' run/forge/result.log | grep -F "rejected $why" | grep -Fq " at app/forge_tests.blood:$at:" || wrong "another reason"
  # The same without that one line builds and passes, so nothing else is wrong with it.
  sed -i '/\/\/ here$/d' run/forge/app/forge_tests.blood
  outside || wrong "fails without the marked line too"
  grep -Eq "executed=1 passed=1 failed=0 skipped=0 refused=0" run/forge/result.log || wrong "no test ran"
  tried=$((tried + 1))
  echo "forge $(basename "$try" .blood): refused, $why"
done
test "$tried" = 9
# Of all that others can call, only seal takes control words.
test "$(grep -hE '^pub fn .*control: *Vec<u64>' controlflow/*.blood | cut -d'(' -f1)" = 'pub fn seal'
echo "PASS controlflow mode=$mode tests=${ONLY:-all}"
