#!/usr/bin/env bash
# Tests and program, optimized, for a sandbox that is already in place. It adds no isolation of its own.
# Run it in the disposable folder that collect.sh made. It writes there.
# Needs only Blood, Clang, coreutils and grep. No Mesa file, reference tool, network or device.
#   release.sh          optimized
#   release.sh --dev    the same without optimizing, for a quick look
set -euo pipefail
mode=${1:---release}
# All that `rehearse` says before its output, which is the same for every kernel and size, and all that `lose` says.
rehearsed="Ticket { owner: Owner { die: 0, context: 1, generation: 1 }, submission: 1 }
doorbell answered: fence arrived false, Phase.InFlight
engine idle: fence arrived false, Phase.InFlight
fence written: fence arrived true, Phase.Complete
released: Phase.Released, output equals the CPU's: true"
lost="card stopped: Front.Hung { 0: Hang.NotMapped { 0: 953482870784 } }
waited long enough: fence arrived false, Phase.InFlight
given up: Phase.Quarantined { 0: Why.Abandoned }
same memory in generation 2: Denied.Held { 0: Role.Code }"
said() { # COMMAND LINES TEXT: `whole` has so many lines, and they begin with TEXT
  if [ "$(grep -c "" whole)" != "$2" ] || [ "$(head -n "$(grep -c "" <<< "$3")" whole)" != "$3" ]; then
    echo "$1 does not say what it should:"; cut -c-200 whole; exit 1
  fi
}
sha256sum --strict --quiet -c inputs.sha256
blood --version
blood check
blood lint
blood test --engine native "$mode" --timeout 300 | tee result
grep -qF "executed=63 passed=63 failed=0 skipped=0 refused=0" result
blood build "$mode" submission.main -o ./program
mkdir made
for kernel in dequant offset unsigned_weight unsigned_offset; do
  for lanes in 1 33 257 1024; do
    for part in descriptor bank; do ./program "$part" "$kernel" "$lanes" > "made/$kernel-$lanes.$part"; done
    ./program commands "$kernel" "$lanes" > "made/$kernel-$lanes.commands"
    # The six launch words, cut out of all commands.
    tail -c +361 "made/$kernel-$lanes.commands" | head -c 24 > "made/$kernel-$lanes.methods"
    ./program rehearse "$kernel" "$lanes" > whole
    said "rehearse $kernel $lanes" 6 "$rehearsed"
    tail -1 whole > "made/$kernel-$lanes.output"
  done
done
cd made
grep -E '\.(descriptor|bank|methods)$' ../dispatch.sha256 > known
test "$(grep -c "" known)" = 48
sha256sum --strict --quiet -c known
echo "48 files equal the frozen dispatch bytes"
test "$(grep -c "" ../expected.sha256)" = 32
sha256sum --strict --quiet -c ../expected.sha256
echo "16 command streams and 16 outputs equal expected.sha256"
# What else the program can show. These bytes are the same for every kernel, so once for each size will do.
../program code dequant 1 > code
for case in dequant-1 offset-33 unsigned_weight-257 unsigned_offset-1024; do
  for part in q x blocks; do ../program "$part" "${case%-*}" "${case#*-}" > "$part-${case#*-}"; done
done
test "$(grep -c "" ../parts.sha256)" = 13
sha256sum --strict --quiet -c ../parts.sha256
echo "13 files with code, inputs and blocks equal parts.sha256"
cd ..
./program lose dequant 257 > whole
said "lose dequant 257" 4 "$lost"
n=0
for args in "" "commands dequant" "commands swap 1" "commands dequant 0" "commands dequant 1025" "commands dequant 01" \
  "commands dequant 1 1" "launch dequant 1" "rehearse dequant -1"; do
  rc=0; ./program $args > refused 2> why || rc=$?
  if [ "$rc" != 2 ] || [ -s refused ] || ! grep -q "^refused: " why; then echo "status $rc for: $args"; exit 1; fi
  n=$((n + 1))
done
rc=0; ./program commands dequant 1 > /dev/full || rc=$?; test "$rc" = 1
echo "$n refusals with status 2 and no output, a lost fence keeps its memory, full disk gives status 1"
sha256sum ./program
echo PASS submission
