#!/usr/bin/env bash
# Optimized tests and program, for a sandbox that is already in place. It adds no isolation of its own.
# Run it in the disposable folder that `check.sh --inputs` made. It writes there.
# Needs only Blood, Clang and coreutils. No Mesa file, reference tool, network or device.
set -euo pipefail
sha256sum --strict --quiet -c inputs.sha256
test "$(sha256sum < expected.sha256)" = "86cd6cb111c9819b794fb385f0f818357dff202e5315edb77bb9359cb438c6ae  -"
test "$(sha256sum < dispatch/vectors_tests.blood)" = "0b2c79d0690b534e96c0352037213728e665cefb83e5e9bf3d59dd11d600f614  -"
test_all() { # COUNT ARGS... and exactly that many have to run and pass
  local count=$1; shift
  blood test --engine native --release "$@" | tee result
  grep -qF "executed=$count passed=$count failed=0 skipped=0 refused=0" result
}
blood --version
cp -r dispatch joined
cp bridge/*.blood joined/
cd joined
test_all 3 -k bridge
cd ../dispatch
blood check
blood lint
test_all 270
# Optimized code has to decide every block of 1 to 1,024 threads and 4 to 255 registers like the rows in verdicts.sha256.
mkdir ../rows
cp address.blood descriptor.blood limits.blood main.blood methods.blood package.blood pointwise.blood ../verdicts/verdicts_tests.blood ../rows/
cd ../rows
test_all 1 -k "verdict rows"
test "$(wc -l < verdicts.tsv)" = 258048
sha256sum --strict --quiet -c ../verdicts/verdicts.sha256
echo "258048 verdicts equal verdicts.sha256"
cd ../dispatch
blood build dispatch.main -o ./program
mkdir made
for kernel in dequant offset unsigned_weight unsigned_offset; do
  for lanes in 1 33 257 1024; do
    for part in descriptor bank methods fields; do ./program "$part" "$kernel" "$lanes" > "made/$kernel-$lanes.$part"; done
  done
done
(cd made; sha256sum --strict --quiet -c ../../expected.sha256)
test "$(ls made | wc -l)" = 64
echo "64 files of the program equal expected.sha256"
n=0
refused() { # REASON ARGS... with the input on stdin
  local rc=0 reason=$1; shift
  timeout 10 ./program "$@" > refused 2> why || rc=$?
  if [ "$rc" != 2 ] || [ -s refused ] || ! grep -qF -- "$reason" why; then echo "status $rc for: $* ($(cat why))"; exit 1; fi
  n=$((n + 1))
}
for args in "" "descriptor dequant" "descriptor swap 1" "descriptor dequant 0" "descriptor dequant 1025" "descriptor dequant 01" \
  "descriptor dequant 1 1" "qmd dequant 1" "read bank"; do refused Refused.Unsupported $args < /dev/null; done
good=made/offset-257.descriptor
words=made/offset-257.methods
test "$(./program read descriptor < $good)" = $'lanes 257\nentry 0x180\nbank 0x3456789a00'
test "$(./program read methods < $words)" = "descriptor 0x56789abc00"
head -c 255 $good > short; refused Refused.WrongLength read descriptor < short
head -c 23 $words > short; refused Refused.WrongLength read methods < short
{ cat $good; printf '\0'; } > long; refused Refused.WrongLength read descriptor < long
{ printf '\1'; tail -c 255 $good; } > bad; refused "bit 0 is set" read descriptor < bad
# The same bit, and no lanes at all. The bit comes first.
{ printf '\1'; head -c 74 $good | tail -c 73; printf '\0\0'; tail -c 180 $good; } > bad; refused "bit 0 is set" read descriptor < bad
{ head -c 74 $good; printf '\0\0'; tail -c 180 $good; } > bad; refused Refused.Unsupported read descriptor < bad
# 0x1000000, below 4 GiB, and then also a wrong first word.
{ head -c 4 $words; printf '\0\0\1\0'; tail -c 16 $words; } > bad; refused Refused.OutOfRange read methods < bad
{ printf '\254'; head -c 4 $words | tail -c 3; printf '\0\0\1\0'; tail -c 16 $words; } > bad; refused "bit 0 is not" read methods < bad
# One byte too many, late or from someone who then keeps the pipe open. The answer must not wait for the end.
mkfifo pipe
for kind in descriptor methods; do
  { cat "made/offset-257.$kind"; sleep 1; printf '\0'; exec sleep 60; } > pipe & writer=$!
  refused Refused.WrongLength read "$kind" < pipe
  kill "$writer"; wait "$writer" || true
done
rc=0; ./program descriptor dequant 1 > /dev/full || rc=$?; test "$rc" = 1
echo "$n refusals with status 2, no output and the right reason, 2 files read back, full disk gives status 1"
sha256sum ./program
echo PASS dispatch
