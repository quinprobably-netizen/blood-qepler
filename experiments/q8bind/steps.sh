#!/usr/bin/env bash
# The checks themselves, inside a tree made by tree.sh. Needs only blood, clang, binutils, coreutils, diffutils, grep and
# sed, and about 1 GB for the check and lint of the whole tree.
#   steps.sh                         development build
#   steps.sh --release               optimized tests and programs
#   steps.sh --widths [--release]    only the widths of the C functions, in either build
#   steps.sh CMD...                  only prepare the fake library, then run CMD
# Use a new tree, home and cache every time: blood 0.0.19 can reuse constants of another build, and nothing here deletes.
set -euo pipefail
cd "$(dirname "$0")/../.."
own=experiments/q8bind
echo "Workspace { members: [\"driver/cuda\", \"experiments/q8\", \"$own/bind\", \"$own/fake\", \"$own/worker\", \"$own/link\"] }" > workspace.blood
# Our declaration of cuLaunchKernel has to be the binding's.
clang -std=c17 -fsyntax-only -Wall -Wextra -Werror -include driver/cuda/cu_abi.h $own/bind/launch.c
# Programs are linked against the fake under a name no driver has, and find it as libcuda.so.1.
mkdir -p lib driver/cuda/link
clang -shared -fPIC -O1 -ffp-contract=off -std=gnu17 -Wall -Wextra -Werror -Idriver/cuda -Wl,-soname,libcuda.so.1 -Wl,-z,now \
  -o lib/libcuda.so.1 $own/fake/fake_q8.c
cp lib/libcuda.so.1 driver/cuda/link/libk80_cuda_link.so
# The build machine finds its libc through this, so it has to stay in there.
system=${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
export LD_LIBRARY_PATH=$PWD/lib$system

# How clang passes the arguments of every C function here, in the files that this build is made of.
#
# The IR that `blood build --emit ir` writes is not that: it says nothing about the options, and for --dev it names -O3
# where the build takes -O0. So Blood gets a compiler that also turns each such file into IR, with the same options.
# The program that this builds has no lock. So it is linked under a library name that nothing provides: however a run
# ends, what it leaves can't load a driver. It is removed as soon as its imports are read.
widths() {  # DIR SOURCE, a C file with the 14 names
  mkdir "$1" "$1/ir"
  local kept; kept=$(realpath "$1")
  clang -shared -fPIC -std=gnu17 -Idriver/cuda -Wl,-soname,libk80_widths_only.so -o driver/cuda/link/libk80_cuda_link.so "$2"
  # Blood keeps the objects of every compiler it has seen and doesn't call that one again for them. It tells compilers
  # apart by their content, so this one says something new each time.
  cat > "$1/cc" <<END
#!/usr/bin/env bash
# $(< /proc/sys/kernel/random/uuid)
file=\${!#} all=("\$@") options=()
if [[ " \$* " == *" -c "* ]] && grep -qE '\b(cu[A-Z]|k80_)[A-Za-z0-9_]*\(' "\$file"; then
  while [ \$# -gt 1 ]; do
    case \$1 in -c | -MD | --) ;; -o | -MF) shift ;; *) options+=("\$1") ;; esac
    shift
  done
  "$(command -v "${BLOOD_CC:-clang}")" "\${options[@]}" -S -emit-llvm -o "$kept/ir/\$(sha256sum < "\$file" | cut -c 1-16).ll" -- "\$file" || exit
  echo "\${options[*]}" >> "$kept/options"
fi
exec "$(command -v "${BLOOD_CC:-clang}")" "\${all[@]}"
END
  chmod 700 "$1/cc"
  trap "rm -f $(printf %q "$kept/program")" EXIT
  BLOOD_CC=$kept/cc blood build $mode q8link.main -o "$1/program"
  chmod a-x "$1/program"
  nm -D --undefined-only "$1/program" | grep -oE "\b(cu[A-Z]|k80_)[A-Za-z0-9_]*" | sort > "$1/imports"
  rm -f "$1/program"
  # An optimizer that only runs when everything is linked would come after what is looked at here.
  local level=-O0; if [ $mode = --release ]; then level=-O3; fi
  test -s "$1/options"
  if grep -vE -- "(^| )$level( |$)" "$1/options" || grep -e -flto "$1/options"; then echo "FAILED options of a $mode build, in $kept"; return 1; fi

  # What C says: the 14 names as cu_abi.h has them, and our own functions as they were compiled.
  { echo '#include "cu_abi.h"'; echo 'void *all[] = {'; driver_names | sed 's/$/,/'; echo '};'; } > "$1/abi.c"
  clang -std=c17 -Idriver/cuda -S -emit-llvm -O0 -o "$1/abi.ll" "$1/abi.c"
  # The binding's launch for another kernel is in the same C file, and nobody calls it.
  { signatures declare "$1/abi.ll"; signatures define "$1"/ir/*.ll | grep -v '@k80_launch_pointwise('; } | sort -u > "$1/wanted"
  test "$(wc -l < "$1/wanted")" = 17
  signatures 'call|invoke' "$1"/ir/*.ll | sort -u > "$1/called"
  signatures declare "$1"/ir/*.ll | sort -u > "$1/declared"
  if ! diff "$1/wanted" "$1/called" || comm -13 "$1/wanted" "$1/declared" | grep .; then echo "FAILED widths of the C functions, in $kept"; return 1; fi
  cat "$1/called"
  echo "17 C functions are called with the widths they have, at $level"
}
driver_names() { grep -oE "\bcu[A-Z][A-Za-z0-9_]*\(" driver/cuda/cu_abi.h | tr -d '(' | sort -u; }
# `i32 @cuMemFree_v2(i64)` for every line of these files that calls, declares or defines one of our C functions.
# A handle is a pointer in C and a u64 in Blood. Both go as 64 bits in the same registers, so ptr is written as i64 here.
# Whatever else changes how a value is passed stays in: a narrower type and how it is extended, a copy on the stack,
# another calling convention.
signatures() {  # WORDS FILE...
  grep -hE "^ *(%[^ ]+ = )?((tail|musttail|notail) )?($1) .*@(cu[A-Z]|k80_)[A-Za-z0-9_]*\(" "${@:2}" | sed -E "
    s/^ *(%[^ ]+ = )?((tail|musttail|notail) )?($1) //
    # The type of the function in front of its name, then what is known about a value, e.g. range(i32 0, 2).
    s/ \([^()]*\) @/ @/
    s/\b(byval|sret|byref|inalloca|preallocated)\([^()]*\)/\1/g
    s/\b[a-z_]+ ?\((\([^()]*\)|[^()])*\)//g
    s/^ *((dso_local|noundef|nonnull|noalias) +)*//
    s/\).*/)/
    s/\bptr\b/i64/g
    s/\b([a-z0-9]+)( [^,()]*)? (zeroext|signext|inreg|byval|sret|byref|inalloca|preallocated)\b/\1:\3/g
    s/([(,] ?)([a-z0-9:]+)[^,()]*/\1\2/g"
}

mode=--dev
case "${1:-}" in
  "") ;;
  --release) mode=--release ;;
  --widths)
    if [ "${2:-}" = --release ]; then mode=--release; fi
    widths widths $own/fake/fake_q8.c
    exit ;;
  *) exec "$@" ;;
esac

blood --version
blood check
blood lint

echo "== tests without a driver, then against the fake library"
tested() {  # HOW MANY, FILE, OPTIONS
  blood test "$own/bind/$2" --timeout 120 "${@:3}" | tee tested
  grep -q "executed=$1 passed=$1 failed=0 skipped=0 refused=0" tested
}
tested 12 host_tests.blood --engine vm
tested 24 run_tests.blood --engine native $mode
tested 8 serve_tests.blood --engine native $mode

echo "== two processes"
blood build $mode q8worker.main -o ./program
blood build $mode q8fake.main -o ./q8input
$own/faults.sh ./program ./q8input ./cases | tee tested
grep -qx "80 of 80 cases between processes as expected" tested

echo "== a library that is not the fake"
# The 14 names of the binding, each of which ends the program, and the mark of the fake with another answer.
driver_names > names
test "$(wc -l < names)" = 14
{ echo '#include <stdlib.h>'; sed 's/.*/int &(void) { abort(); }/' names; } > stub.c
mkdir stub other
clang -shared -fPIC -Wl,-soname,libcuda.so.1 -o stub/libcuda.so.1 stub.c
{ cat stub.c; echo 'int k80_fake_driver(void) { return 0; }'; } > other.c
clang -shared -fPIC -Wl,-soname,libcuda.so.1 -o other/libcuda.so.1 other.c
for library in other stub; do
  rc=0; LD_LIBRARY_PATH=$PWD/$library$system ./program 0 8 0 845 < cases/in8 > refused 2> why || rc=$?
  echo "$library: status $rc"
  test ! -s refused
  case $library in other) test $rc = 5 ;; stub) test $rc = 127; grep -q "undefined symbol: k80_fake_driver" why ;; esac
done

echo "== the worker without its lock, linked against the 14 names and never started"
widths widths stub.c
diff names widths/imports
echo "imports the 14 names and nothing else of a driver"

echo "== what another package can see and do"
{
  blood map $own/bind --sig | sed -n 's/^ *pub /pub /p'
  blood show q8bind.{Ready,Fault,Trouble,Step,Cause,Role,Mismatch,Partner,Api} | sed -E 's/^ *[0-9]+ \| ?//; /^ *\/\/|^namespace|^$/d'
} > surface
diff $own/forge/surface.txt surface
# Last, because the tree does not compile after this.
for part in names calls; do
  cp $own/forge/$part.txt $own/worker/forge.blood
  if blood check $own/worker/forge.blood > $part.out 2>&1; then echo "every one of $part.txt was accepted"; exit 1; fi
done
{
  sed -nE 's/.*rejected ([a-z_]+): (q8bind\.[A-Za-z_]+).*/\1 \2/p' names.out
  sed -nE 's/.*rejected ([a-z_]+):.*\(q8worker\.([a-z_]+)\) at .*/\1 \2/p' calls.out
} | sort > refusals
diff $own/forge/expected refusals
echo "$(wc -l < refusals) attempts refused by the compiler"
sha256sum program lib/libcuda.so.1
echo "PASSED, ${mode#--} build, fake library only"
