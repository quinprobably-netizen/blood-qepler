#!/usr/bin/env bash
# Two real workers on the fake library: all four cuts, and what is left when something breaks between the processes.
#   faults.sh WORKER INPUT-MAKER DIR      with the fake library in LD_LIBRARY_PATH
# DIR is made here. Each case gets a directory of its own in it, and nothing is deleted.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); real=$(realpath "$1") maker=$(realpath "$2")
# A live worker binds to whatever driver it finds. A test worker needs k80_fake_driver, which NVIDIA's lacks. So nothing
# that doesn't need it is started here, whatever its name is. The name is looked at as well. The maker of the inputs is
# started too, and has no business with a driver at all.
names="${1##*/} ${real##*/}"
if ! nm -D --undefined-only -- "$real" 2> /dev/null | grep '^ *U k80_fake_driver$' > /dev/null || [[ "${names,,}" == *live* ]]; then
  echo "faults.sh: $1 is not a test worker. Nothing was started" >&2; exit 64
fi
names="${2##*/} ${maker##*/}"
if [ ! -r "$maker" ] || nm -D --undefined-only -- "$maker" 2> /dev/null | grep '^ *[Uw] cu[A-Z]' > /dev/null || [[ "${names,,}" == *live* ]]; then
  echo "faults.sh: $2 can use a driver, so it is not a maker of inputs. It is not a test worker. Nothing was started" >&2; exit 64
fi
mkdir -- "$3" && d=$(realpath "$3") || exit 1
# Only these from here on, for two.sh and the workers too. A tool that another machine lacks is then missing here as well.
mkdir "$d/bin" || exit 1
for tool in bash cat chmod cmp cp cut dd grep head ls mkdir mkfifo mv nm paste realpath rm rmdir sed sha256sum sleep stat tail timeout true; do
  ln -s "$(command -v "$tool")" "$d/bin/$tool" || exit 1
done
ln -s "$(type -P printf)" "$d/bin/printf" && export PATH=$d/bin || exit 1
failed=0 cases=0 c=
"$maker" 2 > "$d/in2" && "$maker" 8 > "$d/in8" || exit 1

# The worker with a fault, an attribute and a log of its own for each die. exec keeps the process id. BEFORE runs before
# it starts, SPOIL is a sed command for what it says, and AFTER runs once it has ended.
cat > "$d/worker" <<EOF
#!/usr/bin/env bash
echo \$\$ > "\$CASE/pid\$1"
fault=FAULT\$1 attribute=ATTRIBUTE\$1 before=BEFORE\$1 spoil=SPOIL\$1 after=AFTER\$1
eval "\${!before-}"
export FAKE_CUDA_LOG="\$CASE/log\$1" FAKE_CUDA_FAULT="\${!fault-}" FAKE_CUDA_ATTRIBUTE="\${!attribute-}"
[ "\${!spoil-}\${!after-}" ] || exec "$real" "\$@"
"$real" "\$@" | LC_ALL=C sed -u "\${!spoil-}"
status=\${PIPESTATUS[0]}
eval "\${!after-}"
exit \$status
EOF
chmod +x "$d/worker"

fresh() { cases=$((cases + 1)); c=$d/$cases; mkdir "$c"; export CASE=$c; }
same() {  # TITLE GOT WANT
  [ "$2" = "$3" ] || { failed=$((failed + 1)); printf 'FAILED %s, in %s\n  got  %s\n  want %s\n' "$1" "$c" "$2" "$3"; }
}
ends() { for n in 0 1; do tail -n 1 "$c/log$n" 2> /dev/null | grep '^exit' || echo running; done | paste -sd '|'; }
# The smallest cut, or CUT. Says how two.sh ended, how it saw the workers end, whether there is a result, and how each fake ended.
pair() {
  local cut=${CUT:-8 512 333}
  "$@" bash "$here/two.sh" "$d/worker" "$d/in${cut%% *}" $cut "$c/two" 2> "$c/err"
  echo "$? ($(sed -n 's/^two.sh: no result, the workers ended with //p' "$c/err")) $([ -e "$c/two/result" ] && echo result || echo none) | $(ends)"
}
RAN='exit calls=29 launches=1 misuse=0 left=0'
GAVE_UP='exit calls=24 launches=0 misuse=0 left=0'  # Everything in place, and all of it given back.

"$maker" cuts > "$d/cuts" || exit 1
# Two loops below read this list, and one that is too short would only make them shorter.
same 'all four cuts' "$(cut -d ' ' -f 1-3 "$d/cuts" | paste -sd '|')" '2 3328 3328|2 3405 3251|8 512 333|8 423 422'
while read -r -u 7 count first second digest; do
  fresh
  bash "$here/two.sh" "$d/worker" "$d/in$count" "$count" "$first" "$second" "$c/two"
  same "cut $count $first $second" "$? $(sha256sum < "$c/two/result" | cut -c 1-64) $(ends)" "0 $digest $RAN|$RAN"
done 7< "$d/cuts"

# Both workers were given the same die under two ordinals.
fresh; same 'one die twice' "$(ATTRIBUTE0='33 131' ATTRIBUTE1='33 131' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"

# READY arrives changed. Neither worker may start, although one of them could not know.
fresh; same 'the other die in a line' "$(SPOIL1='s/"bus":132/"bus":131/' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"
fresh; same 'a die that cannot be' "$(SPOIL0='s/"domain":0,"bus":131/"domain":-1,"bus":-1/' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"
fresh; same 'a bus beyond the last' "$(SPOIL1='s/"bus":132/"bus":388/' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"
fresh; same 'the digest of something else' "$(SPOIL1='s/"input":"ab/"input":"ba/' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"
fresh; same 'the other half in a line' "$(SPOIL0='s/"from":0,"fours":512/"from":512,"fours":333/' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"
fresh; same 'more in a line' "$(SPOIL0='1s/$/ /' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"

# One worker fails before READY. The other hears nothing, starts nothing and gives everything back.
fresh; same 'no driver on die 1' "$(FAULT1='1 refuse 100' pair)" "1 (3 and 3) none | $GAVE_UP|exit calls=1 launches=0 misuse=0 left=0"
fresh; same 'no memory on die 0' "$(FAULT0='16 refuse 2' pair)" "1 (3 and 3) none | exit calls=19 launches=0 misuse=0 left=0|$GAVE_UP"
fresh; same 'a bad copy on die 1' "$(FAULT1='20 skip 256' pair)" "1 (3 and 3) none | $GAVE_UP|$GAVE_UP"

# One worker fails after GO. The other die finishes and gives back what it has, but there is no result.
fresh; same 'a refused launch on die 0' "$(FAULT0='21 refuse 1' pair)" "1 (3 and 0) none | exit calls=26 launches=1 misuse=0 left=0|$RAN"
fresh; same 'a failed wait on die 1' "$(FAULT1='22 refuse 999' pair)" "1 (0 and 3) none | $RAN|exit calls=22 launches=1 misuse=0 left=4"
fresh; same 'a failed release on die 1' "$(FAULT1='26 refuse 1' pair)" "1 (0 and 3) none | $RAN|exit calls=29 launches=1 misuse=1 left=0"

# Both dies did everything right, and what one worker says about it does not fit.
fresh; same 'another digest' "$(SPOIL1='s/"sha256":"/&0/' pair)" "1 (0 and 0) none | $RAN|$RAN"
fresh; same 'another length' "$(SPOIL0='s/"bytes":8192/"bytes":8191/' pair)" "1 (0 and 0) none | $RAN|$RAN"
fresh; same 'a byte more' "$(AFTER1='printf x' pair)" "1 (0 and 0) none | $RAN|$RAN"
fresh; same 'a bad end after the result' "$(AFTER1='exit 9' pair)" "1 (0 and 9) none | $RAN|$RAN"

# Whatever stops before GO, two.sh ends by itself, says which worker is left, and neither die has launched. Here it is
# ended by this script.
stalled() {  # TITLE WANT
  local got left; got=$(READY_SECONDS=2 pair timeout -s KILL 12)
  left=$(sed -nE 's/^two.sh: the worker of die ([01]) got no GO and has not ended. It is process ([0-9]+)$/\1 \2/p' "$c/err")
  # The die that WANT has a - for, and the process that its worker wrote down.
  local die=0; if [[ $2 == *' and -)'* ]]; then die=1; fi
  local pid; pid=$(< "$c/pid$die")
  same "$1" "$got, left: $left" "$2, left: $die $pid"
  kill -KILL "$pid"
}
line() {  # DIE COUNT FROM FOURS: what that die's worker says for the reference input.
  printf '{"domain":0,"bus":%d,"device":0,"count":%d,"from":%d,"fours":%d,"input":"%s"}\n' $((131 + $1)) "$2" "$3" "$4" "$(sha256sum < "$d/in$2" | cut -c 1-64)"
}
fresh; FAULT1='13 hang 0' stalled 'a hang before READY' "1 (3 and -) none | $GAVE_UP|running"
fresh; FAULT0='13 hang 0' stalled 'a hang on die 0 before READY' "1 (- and 3) none | running|$GAVE_UP"
# Die 1 gets no input after that, so it asks its driver nothing.
fresh; BEFORE0='exec sleep 30' stalled 'die 0 does not read' "1 (- and 2) none | running|running"
same 'die 1 is not asked for anything' "$(cat "$c/log1" 2> /dev/null | grep -c .)" 0
fresh; BEFORE1='exec sleep 30' stalled 'die 1 does not read' "1 (3 and -) none | $GAVE_UP|running"
fresh; BEFORE1='head -c 108160 > /dev/null; printf "{"; exec sleep 30' stalled 'half a line' "1 (3 and -) none | $GAVE_UP|running"
# READY after a part of the input. What is left of it fills the 16 pages of the pipe, so there is no room for GO.
fresh; CUT='2 3405 3251' READY=$(line 0 2 0 3405) BEFORE0='head -c 147456 > /dev/null; echo "$READY"; exec sleep 30' stalled 'no room for GO' "1 (- and 3) none | running|$GAVE_UP"

# GO is on its way when the time runs out: whatever writes it needs longer to say so than there is. Die 0 has it then, so
# two.sh waits for it, also past the 3 + 3 seconds that a worker without GO has. Die 1 gets none any more.
mkdir "$d/slow"
for tool in dd printf; do printf '#!/usr/bin/env bash\n"%s" "$@"; status=$?; sleep 4; exit $status\n' "$d/bin/$tool" > "$d/slow/$tool"; chmod +x "$d/slow/$tool"; done
fresh; same 'GO at the last moment' "$(PATH=$d/slow:$PATH READY_SECONDS=3 AFTER0='sleep 9' pair timeout -s KILL 20)" "1 (0 and 3) none | $RAN|$GAVE_UP"

# With GO, a hung call ends only when the supervisor ends the whole group. timeout stands in for it.
fresh; FAULT1='18 refuse 1;19 hang 0' pair timeout -s KILL 4 > /dev/null
same 'the reason, although a release hangs' "$(grep Write "$c/err")" 'failing: Trouble { step: Step.Write { 0: Role.Out }, cause: Cause.Driver { 0: 1 } }'
fresh; same 'a hang after GO' "$(FAULT1='22 hang 0' pair timeout -s KILL 8)" "137 () none | $RAN|running"
fresh; FAULT1='26 refuse 1;27 hang 0' pair timeout -s KILL 4 > /dev/null
same 'the reason, although the next release hangs' "$(cat "$c/err")" 'failing: Trouble { step: Step.Free { 0: Role.Out }, cause: Cause.Driver { 0: 1 } }'

# two.sh is still listening to die 0, so all 52 KiB from die 1 have to fit into its pipe. No half has more than 54.
fresh; FAULT0='22 hang 0' timeout -s KILL 6 bash "$here/two.sh" "$d/worker" "$d/in2" 2 3405 3251 "$c/two" 2> "$c/err"
same 'a hang on die 0 after GO' "$? $([ -e "$c/two/result" ] && echo result || echo none) $(ends)" "137 none running|$RAN"

# Both kernels run at once, on buffers with the same addresses. Neither wait comes back, so both are still running.
fresh; same 'two kernels at once' "$(FAULT0='22 hang 0' FAULT1='22 hang 0' pair timeout -s KILL 4)" "137 () none | running|running"
for n in 0 1; do
  same "the kernel of die $n" "$(tail -n 2 "$c/log$n" | grep -oE '^cu[A-Za-z]+ die=.|entry=[a-z0-9_]+|part=.*' | paste -sd ' ')" \
    "cuLaunchKernel die=$n entry=q8_slice8_$([ $n = 0 ] && echo 512 || echo 333) part=0x7005fffe0100 out=0x700700020100 = 0 cuCtxSynchronize die=$n"
done

# The coordinator alone is killed while it waits for READY from die 1. Die 0 gives everything back by itself.
fresh
FAULT1='13 hang 0' bash "$here/two.sh" "$d/worker" "$d/in8" 8 512 333 "$c/two" 2> "$c/err" & coordinator=$!
waiting='nobody waits'
for _ in {1..50}; do sleep 0.1; [ "$(grep -c . "$c/log0" 2> /dev/null)" = 20 ] && [ "$(grep -c . "$c/log1" 2> /dev/null)" -ge 12 ] && waiting='both wait' && break; done
kill -KILL "$coordinator"; wait "$coordinator" 2> /dev/null
for _ in {1..50}; do grep -q '^exit' "$c/log0" && break; sleep 0.1; done
same 'the coordinator is killed' "$waiting, $(ends)" "both wait, $GAVE_UP|running"
kill -KILL "$(< "$c/pid1")"  # Hung on purpose, and started by this script.

# Requests that have to end before there is a worker. The wrapper leaves its process id the moment it starts. DIR is gone.
stopped() {  # TITLE WHY WHOLE CUT...
  timeout -s KILL 8 bash "$here/two.sh" "$d/worker" "$3" "${@:4}" "$c/two" 2> "$c/err"
  same "$1" "$? $(cat "$c/err") $(ls "$c" | grep -c '^pid') $([ -e "$c/two" ] && echo DIR || echo gone)" "1 two.sh: $2. Nothing was started 0 gone"
}
# A worker is ready and then gone. If it is die 0's, GO stops there. If it is die 1's, die 0 has its own GO already.
gone='head -c 108160 > /dev/null; echo "$READY"; exit 7'
fresh; same 'die 0 is gone after READY' "$(READY=$(line 0 8 0 512) BEFORE0=$gone pair)" "1 (7 and 3) none | running|$GAVE_UP"
fresh; same 'die 1 is gone after READY' "$(READY=$(line 1 8 512 333) BEFORE1=$gone pair)" "1 (0 and 7) none | $RAN|running"

long='WHOLE is not exactly 108160 bytes'
# The disk is full after 100 KiB of the copy.
fresh; (trap '' XFSZ; ulimit -f 100; bash "$here/two.sh" "$d/worker" "$d/in8" 8 512 333 "$c/two" 2> "$c/err")
same 'no room for the input' "$? $(tail -n 1 "$c/err") $(ls "$c" | grep -c '^pid') $([ -e "$c/two" ] && echo DIR || echo gone)" '1 two.sh: WHOLE could not be copied. Nothing was started 0 gone'
# A whole reduction and then a line for die 0, as if die 1 were ready. Die 1 is not even there.
fresh; { cat "$d/in8"; line 1 8 512 333; } > "$c/whole"; FAULT1='1 refuse 100' stopped 'a line behind the input' "$long" "$c/whole" 8 512 333
fresh; { cat "$d/in8"; head -c 16 /dev/zero; } > "$c/whole"; stopped 'one vector more' "$long" "$c/whole" 8 512 333
fresh; { cat "$d/in8"; echo; } > "$c/whole"; stopped 'one byte more' "$long" "$c/whole" 8 512 333
fresh; head -c 108159 "$d/in8" > "$c/whole"; stopped 'one byte less' "$long" "$c/whole" 8 512 333
fresh; stopped 'the other reduction' "$long" "$d/in2" 8 423 422
fresh; stopped 'the other reduction, too short' 'WHOLE is not exactly 212992 bytes' "$d/in8" 2 3405 3251
fresh; stopped 'no end' 'WHOLE is not a file' /dev/zero 8 512 333
fresh; stopped 'no file' 'WHOLE is not a file' "$c/whole" 8 512 333
for cut in '8 333 512' '8 845 0' '2 512 333' '8 0512 333' '8 512 333+0'; do fresh; stopped "cut $cut" 'no such cut' "$d/in8" $cut; done
# A library without the mark, and none but those of the system.
mkdir "$d/plain"; echo libcuda > "$d/plain/libcuda.so.1"
system=; [[ $LD_LIBRARY_PATH == *:* ]] && system=${LD_LIBRARY_PATH#*:}
fresh; LD_LIBRARY_PATH=$d/plain:$LD_LIBRARY_PATH stopped 'another library' 'this is only for the fake library' "$d/in8" 8 512 333
fresh; LD_LIBRARY_PATH=$system stopped 'no library' 'this is only for the fake library' "$d/in8" 8 512 333
# The name alone is not the function.
mkdir "$d/named"; echo k80_fake_driver > "$d/named/libcuda.so.1"
fresh; LD_LIBRARY_PATH=$d/named:$LD_LIBRARY_PATH stopped 'a text with the name in it' 'this is only for the fake library' "$d/in8" 8 512 333
fresh; LD_PRELOAD=libm.so.6 stopped 'a library in front' 'LD_PRELOAD and LD_AUDIT can bring another library' "$d/in8" 8 512 333
for limit in 0 x 1.5; do fresh; READY_SECONDS=$limit stopped "READY_SECONDS=$limit" 'READY_SECONDS is not a whole number from 1 to 99999' "$d/in8" 8 512 333; done

# WHOLE is overwritten once the workers start. What they get is what was checked.
fresh; cp "$d/in8" "$c/whole"
BEFORE0='head -c 200000 /dev/zero > "$CASE/whole"' bash "$here/two.sh" "$d/worker" "$c/whole" 8 512 333 "$c/two"
same 'an input that changes' "$? $(cmp "$c/two/whole" "$d/in8" && echo sent) $(sha256sum < "$c/two/result" | cut -c 1-64) $(ends)" "0 sent $(grep '^8 512 ' "$d/cuts" | cut -d ' ' -f 4) $RAN|$RAN"
fresh; timeout -s KILL 8 bash "$here/two.sh" "$c/nothing" "$d/in8" 8 512 333 "$c/two" 2> "$c/err"
same 'no worker' "$? $(tail -n 1 "$c/err")" '1 two.sh: no result, the workers ended with 127 and 127'

# One worker on its own.
alone() { "$d/worker" "$@" 2> /dev/null; }
fresh; alone 0 8 0 845 < "$d/in8" > /dev/full; same 'a full disk' "$? $(ends)" "1 $RAN|running"
fresh; alone 0 8 0 845 < "$d/in8" | true; same 'nobody reads the result' "${PIPESTATUS[0]} $(ends)" "1 $RAN|running"
fresh; alone 0 8 0 512 < "$d/in8" > /dev/full; same 'nobody hears READY' "$? $(ends)" "3 $GAVE_UP|running"
# With the other half's line already behind its input. Each half on either die: 512 and 333 vectors take different numbers
# of blocks, bytes and registers, and nothing may depend on which die has more.
while read -r -u 7 count first second digest; do
  fresh
  { cat "$d/in$count"; line 0 "$count" "$first" "$second"; } | alone 1 "$count" 0 "$first" > "$c/1"; status=${PIPESTATUS[1]}
  { cat "$d/in$count"; line 1 "$count" 0 "$first"; } | alone 0 "$count" "$first" "$second" > "$c/0"; status+=${PIPESTATUS[1]}
  joined=$({ tail -c $((16 * first)) "$c/1"; tail -c $((16 * second)) "$c/0"; } | sha256sum | cut -c 1-64)
  same "cut $count $first $second on exchanged dies" "$status $joined $(ends)" "00 $digest $RAN|$RAN"
done 7< "$d/cuts"
# The reader takes READY and goes. Only then does GO arrive.
fresh
{ cat "$d/in8"; until [ -e "$c/heard" ]; do sleep 0.05; done; line 1 8 512 333; } | alone 0 8 0 512 | { head -n 1 > "$c/1"; exec <&-; : > "$c/heard"; }
same 'nobody listens after GO' "${PIPESTATUS[1]} $(cat "$c/1") $(ends)" "1 $(line 0 8 0 512) $RAN|running"
for spoil in 's/"domain":0,"bus":132/"domain":-1,"bus":-1/' 's/"bus":132/"bus":256/' 's/"input":".*"/"input":""/' 's/"input":"ab/"input":"ba/' 's/"bus":132/"bus":131/'; do
  fresh; { cat "$d/in8"; line 1 8 512 333 | sed "$spoil"; } | alone 0 8 0 512 > /dev/null
  same "a worker told $spoil" "${PIPESTATUS[1]} $(ends)" "3 $GAVE_UP|running"
done
for args in '' '0 8 0' '0 8 0 844' '0 8 1 512' 'x 8 0 845'; do
  fresh; alone $args < "$d/in8" > "$c/out"; same "arguments '$args'" "$? $(stat -c %s "$c/out") $(ends)" '2 0 running|running'
done
fresh; head -c 108159 "$d/in8" | alone 0 8 0 845 > "$c/out"; same 'a byte too few' "${PIPESTATUS[1]} $(stat -c %s "$c/out") $(ends)" '2 0 running|running'
# Nothing comes behind a whole reduction, not even a good GO.
fresh; { cat "$d/in8"; line 1 8 512 333; } | alone 0 8 0 845 > "$c/out"; same 'a line behind a whole reduction' "${PIPESTATUS[1]} $(stat -c %s "$c/out") $(ends)" '2 0 running|running'
fresh; alone 0 8 0 845 < "$d/in2" > "$c/out"; same 'the other reduction, alone' "$? $(stat -c %s "$c/out") $(ends)" '2 0 running|running'

echo "$((cases - failed)) of $cases cases between processes as expected"
[ "$failed" = 0 ]
