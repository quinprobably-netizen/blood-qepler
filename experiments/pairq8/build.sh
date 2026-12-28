#!/usr/bin/env bash
# Build the programs of the drill in the current directory, which has to be empty, from the tree this lies in.
#   build.sh --dev|--release PAIR [PART...]   parts are fake, trip, worker, input, pair. All of them by default
#   build.sh tests PAIR                       check, lint and test the coordinator's package instead
# PAIR is the coordinator's package: pair/ beside this, or a changed copy. Needs blood, clang, binutils, coreutils,
# findutils, grep and sed, and a sandbox around it.
set -euo pipefail
umask 077
[[ -z $(find /dev -name 'nvidia*' -o -name dri -o -name kfd) && $(awk -F: 'NR > 2 {print $1}' /proc/net/dev | xargs) == lo ]]
[[ ! -e ./own && ! -e ./tree ]] || { echo "build.sh: run in a clean working directory without ./own or ./tree" >&2; exit 64; }
root=$(cd "$(dirname "$0")/../.." && pwd)
mode=$1 changed=$(realpath -e -- "$2")
shift 2
parts=" ${*:-fake trip worker input pair} "
export HOME=$PWD/own XDG_CACHE_HOME=$PWD/own/cache

# A tree, a home and a cache for every call of the compiler. Blood 0.0.19 can return the object of another source when
# two builds share them.
tree() {  # MEMBER...
    rm -rf ./own ./tree
    mkdir -p own/cache tree/driver/cuda/link tree/experiments/pairq8
    cp -r "$root/driver" tree/
    cp -r "$root"/experiments/{q8,q8bind} tree/experiments/
    cp -r "$changed" tree/experiments/pairq8/pair
    [[ ! -e out/fake/libcuda.so.1 ]] || cp out/fake/libcuda.so.1 tree/driver/cuda/link/libk80_cuda_link.so
    printf 'Workspace { members: [%s] }\n' "$(printf '"%s", ' "$@" | sed 's/, $//')" > tree/workspace.blood
}
worker=(driver/cuda experiments/q8 experiments/q8bind/bind experiments/q8bind/fake experiments/q8bind/worker)
pair=(experiments/q8 experiments/pairq8/pair)

if [[ $mode == tests ]]; then
    tree "${pair[@]}"
    cd tree
    blood check experiments/pairq8/pair
    blood lint experiments/pairq8/pair
    exec blood test experiments/pairq8/pair/pair_tests.blood --engine native --timeout 60
fi
[[ $mode == --dev || $mode == --release ]]
mkdir -p out/fake
if [[ $parts == *" fake "* ]]; then  # The flags are those of q8bind/steps.sh.
    clang -shared -fPIC -O1 -ffp-contract=off -std=gnu17 -Wall -Wextra -Werror -I"$root/driver/cuda" -Wl,-soname,libcuda.so.1 -Wl,-z,now \
        -o out/fake/libcuda.so.1 "$root/experiments/q8bind/fake/fake_q8.c"
fi
[[ $parts != *" trip "* ]] || clang -shared -fPIC -O1 -std=gnu17 -Wall -Wextra -Werror -o out/trip.so "$root/experiments/pairq8/test/trip.c"
[[ $parts != *" worker "* ]] || { tree "${worker[@]}"; (cd tree; blood build "$mode" q8worker.main -o ../out/worker); }
[[ $parts != *" input "* ]] || { tree "${worker[@]}"; (cd tree; blood build "$mode" q8fake.main -o ../out/input); }
refuse() { if grep -E -- "$1"; then echo "$2" >&2; exit 1; fi; }
if [[ $parts == *" pair "* ]]; then
    tree "${pair[@]}"
    (cd tree; blood build "$mode" pairq8.main -o ../out/pair)
    # The coordinator itself can't reach a driver, not even the fake one.
    nm -D --undefined-only out/pair > names
    readelf -dW out/pair > dynamic
    refuse ' (cu[A-Z]|k80_)' "the coordinator imports a driver call" < names
    sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' dynamic > needed
    grep -qx 'libc\.so\.6' needed
    sed -E '/^(lib(c|m|dl|rt|pthread)\.so\.[0-9]+|libgcc_s\.so\.1|ld-linux-x86-64\.so\.2)$/d' needed | refuse . "the coordinator needs another library"
fi
for program in out/worker out/input out/pair; do
    [[ ! -e $program ]] || readelf -dW "$program" | refuse 'RPATH|RUNPATH' "$program brings a library path"
done
rm -rf ./own ./tree
(cd out; find . -type f -printf '%P\n' | LC_ALL=C sort | xargs sha256sum)
