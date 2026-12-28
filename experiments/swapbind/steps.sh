#!/usr/bin/env bash
# The checks themselves, inside a tree made by tree.sh. Needs blood, clang, binutils, coreutils, findutils, grep, sed and
# python3, and patch unless fake/fake.patch is gone and driver/fake/fake_cuda.c has it already.
#   steps.sh                 development build
#   steps.sh --release       optimized programs
#   steps.sh --judge NAME... only the programs and these groups of judge.py
#   steps.sh CMD...          only prepare the fake library, then run CMD
# Start in a new tree with a new home: blood 0.0.19 can reuse the object of another source, and nothing here deletes.
set -euo pipefail
cd "$(dirname "$0")/../.."
own=experiments/swapbind
root=$PWD
# The programs load libcuda.so.1 by name. So there may be no other one here, no device and no network.
nodes=$(find /dev -name 'nvidia*' -o -name dri -o -name kfd)  # On its own, so a find that fails ends this.
[ -z "$nodes" ]
[ "$(tail -n +3 /proc/net/dev | cut -d: -f1 | xargs)" = lo ]
real=$(find -L /usr/ -type f \( -name 'libcuda*' -o -name 'libnvidia*' -o -name 'libnvcuvid*' \) -size +0 2>/dev/null | head -3) || true
[ -z "$real" ] || { echo "not hidden: $real" >&2; exit 1; }
# The same search sees what has to be there.
[ -n "$(find -L /usr/ -type f -name 'clang*' -size +0 2>/dev/null)" ]
mode=--dev; groups=()
case "${1:-}" in "") ;; --release) mode=--release ;; --judge) groups=("${@:2}"); [ "${#groups[@]}" -gt 0 ] ;; *) only=1 ;; esac

# The fake: the frozen source, the patch, and the file with the kernel. The frozen copy itself stays as it is.
mkdir -p fake/driver lib/{fake,strict,stub,other,without} link
cp -r driver/{cuda,fake} fake/driver/
[ ! -e $own/fake/fake.patch ] || patch --quiet --fuzz=0 -d fake -p1 < $own/fake/fake.patch
echo "9ad0914eadf6a8d9c38b60764e060b192d5952d74c7907849a07638e32f36fcf  fake/driver/fake/fake_cuda.c" | sha256sum --strict --quiet -c -
cp $own/fake/exchange.h fake/driver/fake/
one=(clang -std=gnu11 -fPIC -O1 -ffp-contract=off -Wall -Wextra -Werror -Wno-unused-value)
cc=("${one[@]}" -shared -Wl,-soname,libcuda.so.1 -Wl,-z,now)
"${cc[@]}" -o lib/fake/libcuda.so.1 fake/driver/fake/fake_cuda.c
# The same one, dying at any undefined behaviour. For damaged images.
"${cc[@]}" -fsanitize=undefined -fsanitize-trap=undefined -o lib/strict/libcuda.so.1 fake/driver/fake/fake_cuda.c

# What the linker sees: 15 driver names and the lock, doing nothing. The programs never run with it.
grep -hv '^#' driver/abi.txt $own/abi.txt | cut -d' ' -f1 | sort > names
[ "$(wc -l < names)" = 15 ]
{ echo k80_fake_driver; cat names; } | sort > linked
mkdir -p driver/cuda/link
sed 's/.*/int &(void) { return 34; }/' linked > link/stub.c
clang -shared -fPIC -nostdlib -Wl,-soname,libcuda.so.1 -o driver/cuda/link/libk80_cuda_link.so link/stub.c

# The reviewed C function, compared with the binding's header, then put where the package can compile it.
clang -std=c17 -fsyntax-only -Wall -Wextra -Wpedantic -Werror -include driver/cuda/cu_abi.h experiments/swap/launch/abi/launch.c
cp experiments/swap/launch/abi/launch.c $own/bind/

# What a block occupies, and the most it may: the lines of experiments/dispatch as they are, in this package's namespace.
{ echo "namespace swapbind"; echo
  grep -x 'const BLOCK_REGISTERS: u64 = .*' experiments/dispatch/limits.blood; echo
  grep '^priv fn round_up(.* }$' experiments/dispatch/descriptor.blood; echo
  sed -n '/^priv fn occupied_registers(/,/^}$/p' experiments/dispatch/limits.blood; } > $own/bind/occupancy.blood
[ "$(wc -l < $own/bind/occupancy.blood)" = 10 ]
echo "Workspace { members: [\"driver/cuda\", \"experiments/swap/launch\", \"$own/bind\", \"$own/worker\", \"$own/probe\"] }" > workspace.blood
if [ "${only:-}" ]; then exec "$@"; fi

blood --version
if [ "${#groups[@]}" = 0 ]; then blood check; blood lint; fi

# Every program passes binary.py before it starts, and what the loader maps has to be exactly LIBRARIES, by its own account.
# That one stops before the program starts too. judge.py reads looked-at and wants the same files there.
looked_at() {  # FILE LIBRARIES, then how binary.py is asked
  python3 -IB $own/binary.py "${@:3}"
  LD_LIBRARY_PATH=$root/lib/fake LD_TRACE_LOADED_OBJECTS=1 "./$1" | sed -E 's/ \(0x[0-9a-f]+\)$//; s/^\s+//' | grep -v '^linux-vdso' > maps
  [ "$(cut -d' ' -f1 maps | sort | xargs)" = "$2" ]
  sha256sum "$1" >> looked-at
}
# A compiler for one program. It does what Blood asks, and also writes LLVM IR with the same options for each C file and
# for each of Blood's own files that names a C function, into ir/PROGRAM. So the two sides of the C ABI are compared in
# the files that the program is made of. `blood build --emit ir` says nothing about a build's options.
# It is called clang, because Blood picks another linker for a compiler with another name. And Blood keeps the objects of
# a compiler that it knows, by its content, so this one has the program's name in it.
compiler() {  # PROGRAM
  mkdir -p "ir/$1/blood"
  cat > "ir/$1/clang" <<END
#!/usr/bin/env bash
# for $1
set -euo pipefail
file=\${!#} all=("\$@") options=() to=
if [[ " \$* " == *" -c "* ]]; then
  case \$file in
    *.c) of=\$(realpath "\$file"); to=\$(basename "\$(dirname "\$of")")-\$(basename "\$of" .c).ll ;;
    *) if grep -qE '@(cu[A-Z]|k80_|swap_|swapprobe_)[A-Za-z0-9_]*\(' "\$file"; then to=blood/\$(sha256sum < "\$file" | cut -c 1-16).ll; fi ;;
  esac
fi
if [ "\$to" ]; then
  while [ \$# -gt 1 ]; do
    case \$1 in -c | -MD | --) ;; -o | -MF) shift ;; *) options+=("\$1") ;; esac
    shift
  done
  "$clang" "\${options[@]}" -S -emit-llvm -o "$root/ir/$1/\$to" -- "\$file"
  echo "\$to \${options[*]}" >> "$root/ir/$1/options"
fi
exec "$clang" "\${all[@]}"
END
  chmod 700 "ir/$1/clang"
}
clang=$(command -v "${BLOOD_CC:-clang}")
echo "${mode#--}" > mode

echo "== programs"
# The emitter is a program of its own and shares nothing with the workspace, its home included.
mkdir -p emitter images "$HOME/emitter/cache"
cp experiments/swap/*.blood emitter/
(cd emitter; HOME=$HOME/emitter XDG_CACHE_HOME=$HOME/emitter/cache blood build $mode swap.main -o ./emit)
looked_at emitter/emit "/lib64/ld-linux-x86-64.so.2 libc.so.6" alone emitter/emit
emitter/emit swap > images/swap
emitter/emit swap exchange 34 > images/partner34
emitter/emit another_name exchange 33 > images/another_name
python3 -IB swap_check/check.py file images/swap swap 33
python3 -IB swap_check/check.py file images/partner34 swap 34
python3 -IB swap_check/check.py file images/another_name another_name 33
programs=(worker probe)
# These groups need the probe, and so does everything.
case " ${groups[*]-} " in "  " | *" images "* | *" stale "* | *" latched "* | *" sizes "* | *" stops "* | *" review "* | *" binaries "* | *" signatures "*) ;; *) programs=(worker) ;; esac
for program in "${programs[@]}"; do
  compiler $program
  BLOOD_CC=$root/ir/$program/clang blood build $mode swap$program.main -o ./$program
  looked_at $program "/lib64/ld-linux-x86-64.so.2 libc.so.6 libcuda.so.1" program $program libcuda.so.1 $(cat linked)
  grep -Fxq "libcuda.so.1 => $root/lib/fake/libcuda.so.1" maps
done
python3 -IB $own/binary.py library lib/fake/libcuda.so.1 $(cat linked)

# Libraries that are not the fake: one without the lock, one whose lock says no, and one without each of the 15 names. All
# of them end the program at any driver call, and all but the second before it starts. They say when their own code runs.
{ echo '#include <stdlib.h>'; echo '#include <unistd.h>'; echo '__attribute__((constructor)) static void early(void) { if (write(2, "start-up code\n", 14) < 0) abort(); }'; sed 's/.*/int &(void) { abort(); }/' names; } > lib/stub.c
{ cat lib/stub.c; echo 'int k80_fake_driver(void) { return 0; }'; } > lib/other.c
foreign() { mkdir -p "$1"; clang -shared -fPIC -Wl,-soname,libcuda.so.1 -o "$1/libcuda.so.1" "$2"; }
foreign lib/stub lib/stub.c
foreign lib/other lib/other.c
while read -r name; do
  sed "/int $name(/d" lib/other.c > lib/without/$name.c
  foreign lib/without/$name lib/without/$name.c
done < names

# For the group `signatures`: the table, and the fake's own side. The old names without a suffix are in there to catch a
# mix-up. They are nobody's ABI here.
grep -hv '^#' driver/abi.txt $own/{abi,own}.txt > ir.txt
"${one[@]}" -S -emit-llvm -o ir/all.ll fake/driver/fake/fake_cuda.c
grep -vE '@(cuCtxCreate|cuCtxDestroy|cuMemAlloc|cuMemFree|cuMemcpyHtoD|cuMemcpyDtoH)\(' ir/all.ll > ir/fake.ll
if [ "${#groups[@]}" -gt 0 ]; then exec python3 -IB $own/judge.py "$root" "${groups[@]}"; fi

echo "== judge"
python3 -IB $own/judge.py "$root"
sha256sum worker probe lib/fake/libcuda.so.1 images/swap
echo "PASSED, ${mode#--} build. CPU simulation with the fake library only. No GPU, driver or CUDA tool took part."
