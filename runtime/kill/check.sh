#!/usr/bin/env bash
# Kill a worker with SIGKILL at each of its 25 driver calls and require that
# the supervisor's record says incomplete, with nothing published.
#
#   bash runtime/kill/check.sh           build the worker in a disposable copy
#   bash runtime/kill/check.sh WORKER    use one that is already built
#   bash runtime/kill/check.sh --record  only try the record on made-up endings
#
# The driver is the fake. The supervisor here is a stand-in: the one that will
# own a worker on a card needs its own review.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/b2-kill.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
box=(bash "$here/../box.sh" "$work")
cat > "$work/record.sh" <<'RECORD'
# All a supervisor can go by: how the worker ended and what it wrote.
#   complete    exit 0 and exactly one whole line with one number
#   failed      exit 1, nothing written
#   incomplete  any other ending, nothing written
#   violation   exit 0 without that line, or output from a worker that failed
record() {
  if [ "$1" = 0 ]; then
    if [ "$(wc -l < out)" = 1 ] && [ "$(tail -c 1 out | od -An -tx1)" = " 0a" ] &&
       LC_ALL=C grep -aEqx 'complete -?[0-9]+(\.[0-9]+)?' out; then echo complete; else echo violation; fi
  elif [ -s out ]; then echo violation
  elif [ "$1" = 1 ]; then echo failed
  else echo incomplete; fi
}
expect() { [ "$1" = "$2" ] || { echo "$3: recorded $1, expected $2"; exit 1; }; }
RECORD
(
  cd "$work"
  . ./record.sh
  made_up() { printf "$3" > out; expect "$(record "$2")" "$1" "exit $2 with '$3'"; }
  made_up complete 0 'complete -3.0\n'
  made_up complete 0 'complete 64\n'
  made_up failed 1 ''
  made_up incomplete 137 ''
  made_up incomplete 143 ''
  made_up incomplete 2 ''
  for text in '' '\n' 'complete -3' 'complete \n' 'complete\n' 'complete -\n' 'complete 3.\n' 'complete nan\n' \
    ' complete 3\n' 'complete 3 \n' 'complete 3\r\n' 'complete 3\0\n' 'complete 3 4\n' 'complete 3\n\n' \
    '\ncomplete 3\n' 'complete -3\nextra junk\n' 'complete -3\nextra' 'complete 3\ncomplete 3\n'; do
    made_up violation 0 "$text"
  done
  for status in 1 2 101 137; do made_up violation "$status" 'complete -3.0\n'; done
  made_up violation 137 'comp'
)
echo "PASS record: 6 endings accepted as what they are, 23 refused"
if [ "${1:-}" = --record ]; then exit 0; fi
if [ $# -gt 0 ]; then
  cp "$1" "$work/worker"
else
  cp "$here"/../{launch,session,fake}.blood "$here"/*.blood "$work/"
  (cd "$work" && "${box[@]}" bash -ec 'blood --version; blood check; blood lint; blood build launch.main --dev -o worker')
fi
"${box[@]}" bash -euo pipefail -c '
  cd "$1"
  . ./record.sh
  finish() { local s=0; ./worker "$@" >out 2>err || s=$?; record $s; }
  lines() { [ "$(wc -l < err)" = "$1" ] && grep -q "$2" err || { echo "control: unexpected report"; cat err; exit 1; }; }
  expect "$(finish 0 0)" complete control
  # The same copy can return an ordinary error or a process-fatal status.
  expect "$(finish 0 14 1)" failed control
  lines 1 "Driver { 0: 1 } } cleanup=0 quarantined=false"
  expect "$(finish 0 14 719)" failed control
  lines 1 "Driver { 0: 719 } } cleanup=0 quarantined=true"
  # Nothing is released after a failed synchronize, and the report says what is left.
  expect "$(finish 0 17)" failed control
  lines 6 "cleanup=5 quarantined=true"
  expect "$(finish 0 23)" failed control
  lines 1 "cleanup=0 quarantined=true"
  expect "$(finish)" incomplete control
  expect "$(finish 0)" incomplete control
  expect "$(finish 0 x)" incomplete control
  expect "$(finish 0 14 0)" incomplete control
  expect "$(finish 0 14 2147483648)" incomplete control
  expect "$(finish 0 14 x)" incomplete control
  for k in $(seq 25); do
    # The child may not have opened its files when the parent first reads
    # them. Discard the previous record synchronously, then require the
    # complete marker for this position both before and after the kill.
    : >out
    : >err
    printf "stalled %d\n" "$k" >expected
    ./worker "$k" 0 >out 2>err &
    pid=$!
    for _ in $(seq 400); do
      if cmp -s expected err || ! kill -0 "$pid" 2>/dev/null; then break; fi
      sleep 0.05
    done
    if ! cmp -s expected err; then
      kill -KILL "$pid" 2>/dev/null || :
      wait "$pid" 2>/dev/null || :
      echo "call $k: missing or wrong stall marker" >&2
      cat err >&2
      exit 1
    fi
    kill -KILL "$pid" || { echo "call $k: worker already exited"; exit 1; }
    status=0; wait "$pid" 2>/dev/null || status=$?
    [ "$status" = 137 ] || { echo "call $k: status $status"; exit 1; }
    cmp -s expected err || { echo "call $k: marker changed"; exit 1; }
    [ ! -s out ] || { echo "call $k: published before it was killed"; exit 1; }
    expect "$(record "$status")" incomplete "call $k"
    echo "PASS call $k: observed stalled $k, exit $status, empty output"
  done
  echo "PASS killed at each of 25 calls: 25 incomplete, 0 published. Controls: 1 complete, 4 failed, 6 refused."
' _ "$work"
