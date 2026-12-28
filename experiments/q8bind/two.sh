#!/usr/bin/env bash
# PROTOCOL.md shown on the fake library: one reduction on two dies, by two workers that are used once.
#   two.sh WORKER WHOLE COUNT FIRST SECOND DIR
# WHOLE is a file with every panel. FIRST and SECOND are the vectors of the two halves, die 0's first.
# DIR is made here for the pipes, the input as it was sent, and the halves. It stays for the caller to look at and delete,
# unless nothing was started. Exit status 0 with the whole result in DIR/result, or 1 without that file.
# READY_SECONDS is a whole number, 60 by default: from the start until both workers have GO. If that fails, neither gets
# anything more, and they have as long again to give everything back.
#
# NOT FOR A CARD, and it starts nothing without the fake library. Do not take these over into a real coordinator:
#   - A worker that has GO is waited for as long as it takes. A driver call that hangs then hangs this too.
#   - It ends no worker, since that could stop a die in the middle of a kernel. One without GO that doesn't end by itself
#     is named and left behind. If this is killed itself, its workers go on without it. Somebody else has to own all three.
#   - It forgets that a worker was quarantined, and the next request may go to the same die.
#   - Its look at the library is a courtesy. What keeps q8worker from a driver is q8worker: it needs a function that only
#     the fake has, so the loader ends it anywhere else.
set -euo pipefail
LC_ALL=C
worker=$1 whole=$2 count=$3 first=$4 second=$5 d=$6 limit=${READY_SECONDS:-60}
refuse() { echo "two.sh: $1. Nothing was started" >&2; exit 1; }

# Everything about the request is settled before there is a worker.
case "$count $first $second" in
  "2 3328 3328" | "2 3405 3251") bytes=212992 ;;
  "8 512 333" | "8 423 422") bytes=108160 ;;
  *) refuse "no such cut" ;;
esac
[[ $limit =~ ^[1-9][0-9]{0,4}$ ]] || refuse "READY_SECONDS is not a whole number from 1 to 99999"
# The loader takes the first libcuda.so.1 on this path. Without one it would look for the real driver.
[ -z "${LD_PRELOAD-}${LD_AUDIT-}" ] || refuse "LD_PRELOAD and LD_AUDIT can bring another library"
library=
IFS=':;' read -r -a places <<< "${LD_LIBRARY_PATH-}"
for place in "${places[@]}"; do if [ -e "${place:-.}/libcuda.so.1" ]; then library=${place:-.}/libcuda.so.1; break; fi; done
[ "$library" ] && nm -D --defined-only "$library" 2> /dev/null | grep ' T k80_fake_driver$' > /dev/null || refuse "this is only for the fake library"
# A program that doesn't need that function is a live worker, whatever its name is, and would take any driver it finds. A
# script may stand in for a worker or in front of one. This can't see what it starts, so whoever wrote it has to look.
file=$(type -P -- "$worker") || file=$worker
real=$(realpath -- "$file") || refuse "there is no WORKER"
names="${worker##*/} ${real##*/}"
if [[ ${names,,} == *live* ]] || { [ -e "$file" ] && [ "$(head -c 2 -- "$file" 2> /dev/null)" != '#!' ] &&
    ! nm -D --undefined-only -- "$file" 2> /dev/null | grep '^ *U k80_fake_driver$' > /dev/null; }; then refuse "WORKER is not a test worker"; fi
# A worker reads its input and GO from one stream, so a byte too many would be read as GO. Only this copy is sent, and
# nothing that happens to WHOLE from here on counts. One byte more than needed is enough to see that it is too long.
[ -f "$whole" ] || refuse "WHOLE is not a file"
mkdir -m 700 -- "$d"  # Fails if it's there already, so nothing old can count as a result.
trap 'rm -rf -- "$d"' EXIT  # Whatever ends this before there is a worker, DIR goes too.
head -c $((bytes + 1)) -- "$whole" > "$d/whole" || refuse "WHOLE could not be copied"
[ "$(stat -c %s "$d/whole")" = "$bytes" ] || refuse "WHOLE is not exactly $bytes bytes"
chmod 400 "$d/whole"
input=$(sha256sum < "$d/whole" | cut -c 1-64)

# Both ends of every pipe are opened here. <> does not wait for another side, and once it is open nothing else does. A
# worker that ends early then leaves nobody waiting for it.
mkfifo "$d"/{in0,in1,out0,out1}
exec {a}<> "$d/in0" {b}<> "$d/out0" {c}<> "$d/in1" {e}<> "$d/out1"
exec 3> "$d/in0" 4< "$d/out0" 5> "$d/in1" 6< "$d/out1"
exec {in0}< "$d/in0" {out0}> "$d/out0" {in1}< "$d/in1" {out1}> "$d/out1" {a}>&- {b}>&- {c}>&- {e}>&-

# Until GO nothing waits without this deadline. EPOCHREALTIME has six digits behind the point.
within_limit() { deadline=$((${EPOCHREALTIME/./} + limit * 1000000)); }
late() { ((${EPOCHREALTIME/./} >= deadline)); }
left() {  # In seconds, and never 0, which would be no limit for timeout.
  local us=$((deadline - ${EPOCHREALTIME/./}))
  if ((us < 1000)); then us=1000; fi
  printf '%d.%06d' $((us / 1000000)) $((us % 1000000))
}
within_limit

start() {  # ORDINAL FROM FOURS IN OUT. Only its own two ends stay open, so each side sees the other one stop.
  (exec <&"$4" >&"$5" 3>&- 4<&- 5>&- 6<&- {in0}<&- {out0}>&- {in1}<&- {out1}>&-; exec "$worker" "$1" "$count" "$2" "$3") &
}
trap - EXIT
start 0 0 "$first" "$in0" "$out0"; pid0=$!
start 1 "$first" "$second" "$in1" "$out1"; pid1=$!
exec {in0}<&- {out0}>&- {in1}<&- {out1}>&-
trap '' PIPE  # A worker may stop before it has read everything.

# PREPARE: the whole input, from which the worker takes its own rows.
prepare() { timeout --foreground "$(left)" head -c "$bytes" "$d/whole" 2> /dev/null >&"$1"; }  # FD
# READY: one line, once its buffers are in place and read back. No kernel has started, so giving up is safe.
# Only the line that this worker has to write for this input counts, from a die that can exist.
ready() {  # FD FROM FOURS. Leaves the line in $line and the die in $die.
  local n='(0|[1-9][0-9]{0,4})'
  line='' die=''
  IFS= read -r -t "$(left)" line <&"$1" &&
    [[ $line =~ ^\{\"domain\":$n,\"bus\":$n,\"device\":$n,\"count\":$count,\"from\":$2,\"fours\":$3,\"input\":\"$input\"\}$ ]] &&
    ((BASH_REMATCH[1] <= 0xffff && BASH_REMATCH[2] <= 0xff && BASH_REMATCH[3] <= 0x1f)) && die=${BASH_REMATCH[*]:1}
}
# GO: the other one's line, to compare with its own. One that didn't read all of its input may have no room left for it.
# Nothing may end this write halfway, or a worker could have GO while this says that it has none. So dd doesn't wait: a
# line this short goes into the pipe whole or not at all, and the exit status says which. It is only tried again if there
# was no room, and never after the deadline.
go() {  # PIPE LINE
  local why
  until late; do
    why=$(LC_ALL=C dd of="$1" bs=4096 iflag=fullblock oflag=nonblock conv=nocreat,notrunc status=none 2>&1 <<< "$2") && return
    [[ $why == *'Resource temporarily unavailable'* ]] || return 1
    sleep 0.02
  done
  return 1
}

# The first thing that goes wrong ends this, and nothing after it happens. Neither gets GO unless both lines are right.
# Only between the two GOs can one of them be on its way already.
go0='' go1=''
if prepare 3 && prepare 5 && ready 4 0 "$first"; then
  ready0=$line die0=$die
  if ready 6 "$first" "$second" && [ "$die0" != "$die" ] && go "$d/in0" "$line"; then
    go0=yes
    if go "$d/in1" "$ready0"; then go1=yes; fi
  fi
fi
exec 3>&- 5>&-

# A result counts if its length and digest are the ones named before it, and its worker then ends with 0.
collect() {  # FILE FOURS
  local head
  IFS= read -r head && cat > "$1" && [ "$(stat -c %s "$1")" = $((16 * $2)) ] &&
    [ "$head" = "{\"bytes\":$((16 * $2)),\"sha256\":\"$(sha256sum < "$1" | cut -c 1-64)\"}" ]
}
# A worker without GO sees the end of its input and can't start a kernel any more. Nobody listens to it.
good=yes
if [ "$go0" ]; then collect "$d/0" "$first" <&4 || good=; else good=; fi
if [ "$go1" ]; then collect "$d/1" "$second" <&6 || good=; else good=; fi
exec 4<&- 6<&-
within_limit
ended() {  # DIE PID GO. Leaves its exit status in $status, or - if it has no GO and is still there.
  status=0
  if [ ! "$3" ]; then
    while kill -0 "$2" 2> /dev/null; do
      if late; then echo "two.sh: the worker of die $1 got no GO and has not ended. It is process $2" >&2; status=-; return; fi
      sleep 0.02
    done
  fi
  wait "$2" || status=$?
}
ended 0 "$pid0" "$go0"; status0=$status
ended 1 "$pid1" "$go1"; status1=$status
if [ -z "$good" ] || [ "$status0$status1" != 00 ]; then
  echo "two.sh: no result, the workers ended with $status0 and $status1" >&2
  exit 1
fi
cat "$d/0" "$d/1" > "$d/both" && mv "$d/both" "$d/result"
