#!/usr/bin/env bash
# The whole offline check, unoptimized, each step inside box.sh. About a minute and a half.
#   check.sh                 everything
#   check.sh --inputs DIR    then also leave what release.sh needs in DIR, which must not exist yet
# MESA=dir names the folder with the unpacked `mesa-22.3.6`, as in ../dispatch/reference/run.sh, and KERNEL=dir an unpacked
# Linux 7.4-rc7. The stacks need the first, the commands both. What is missing is left out, and the last lines say so.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/submission-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
"$here/collect.sh" "$work/run"
echo "== outputs by definition"
python3 -IB "$here/reference/outputs.py" > "$work/outputs"
grep '\.output$' "$here/expected.sha256" | cmp - "$work/outputs"
echo "== inputs, code and blocks by definition"
python3 -IB "$here/reference/parts.py" "$here" | cmp - "$here/parts.sha256"
echo "== release.sh, unoptimized"
LIMIT=600 "$here/box.sh" "$work" -- bash -c 'cd run && bash release.sh --dev'
if [ -n "${MESA:-}" ]; then
  echo "== stack sizes against Mesa's code"
  bash "$here/reference/stack.sh"
fi
if [ -n "${MESA:-}" ] && [ -n "${KERNEL:-}" ]; then
  echo "== commands against Mesa's code, the fence against nouveau's"
  for case in dequant-1 unsigned_offset-1024; do
    "$here/reference/setup.sh" "$work/run/made/$case.commands" de00020000 1a0000 d 1240000000 56789abc00 e200000040 1
  done
fi
if [ "${1:-}" = --inputs ]; then
  "$here/collect.sh" "$2"
  echo "inputs for release.sh: $(wc -l < "$2/inputs.sha256") files, $(sha256sum < "$2/inputs.sha256" | cut -c-64)"
fi
if [ -n "${MESA:-}" ] && [ -n "${KERNEL:-}" ]; then echo PASSED; else echo "PASSED, without every comparison that needs MESA or KERNEL and hasn't got it"; fi
