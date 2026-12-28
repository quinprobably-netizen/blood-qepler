#!/usr/bin/env bash
# The inner half of `pairrun.sh build`. Runs in its sandbox, in /work, with frozen/ and pair/ laid out.
#   build.sh [PART...]   parts are images, fake, worker, plan. All of them by default
#   build.sh tests       type check, lint and test the Blood packages instead
set -euo pipefail
umask 077
[[ -z $(find /dev -name 'nvidia*' -o -name dri -o -name kfd) && $(awk -F: 'NR > 2 {print $1}' /proc/net/dev | xargs) == lo ]]
parts=" ${*:-images fake worker plan} "

# A home, a cache and a store for every call of the compiler. Blood 0.0.19 can return the object of another source
# when two builds share them.
tree() {
    rm -rf home tree
    mkdir -p home/cache tree/{cuda/link,wire,launch,dual}
    cp frozen/driver/cuda/* tree/cuda/
    cp stub/libk80_cuda_link.so tree/cuda/link/
    cp frozen/runtime/*.blood frozen/driver/seam/driver.blood frozen/driver/pointwise/fixture.blood pair/blood/worker/* tree/launch/
    cp frozen/experiments/dual/*.blood pair/blood/plan/* tree/dual/
    cp pair/blood/wire/* tree/wire/
    echo 'Workspace { members: ["cuda", "wire", "launch", "dual"] }' > tree/workspace.blood
}
cc=(clang -std=gnu11 -shared -fPIC -Wall -Wextra -Werror)

# What the linker sees: the 14 driver names and the lock, doing nothing. It is not on any run-time path.
mkdir -p stub
{ awk '!/^#/ {print $1}' frozen/driver/abi.txt; echo k80_fake_driver; } | sort -u > stub/names
[[ $(wc -l < stub/names) == 15 ]]
sed 's/.*/int &(void) { return 34; }/' stub/names > stub/stub.c
clang -shared -fPIC -nostdlib -Wl,-soname,libcuda.so.1 -o stub/libk80_cuda_link.so stub/stub.c

if [[ $parts == *" tests "* ]]; then
    blood --version
    tree
    (cd tree; blood check; blood lint)
    tree
    (cd tree; blood test --engine native --timeout 60 wire dual)
    exit
fi
if [[ $parts == *" images "* ]]; then
    rm -rf home emitter
    mkdir -p home/cache emitter out/images
    cp frozen/sm37/*.blood emitter/
    (cd emitter; blood build --release sm37.main -o ./emit)
    for name in dequant offset unsigned_weight unsigned_offset; do emitter/emit "$name" > "out/images/$name.cubin"; done
    (cd out/images; sha256sum --strict -c ../../frozen/evidence/sm37/reference.sha256)
fi
if [[ $parts == *" fake "* ]]; then
    rm -rf fake
    mkdir -p fake out/fake out/unlocked
    cp -r frozen/driver fake/
    patch --quiet --fuzz=0 -d fake -p1 < pair/fake.patch
    flags=(-O1 -ffp-contract=off -Wno-unused-value -Wl,-soname,libcuda.so.1 -Wl,-z,now)
    "${cc[@]}" "${flags[@]}" -o out/fake/libcuda.so.1 fake/driver/fake/fake_cuda.c
    # The same without the lock, as any other libcuda.so.1 would be
    { echo '{ global:'; grep -v k80_fake_driver stub/names | sed 's/$/;/'; echo 'local: *; };'; } > fake/exports
    "${cc[@]}" "${flags[@]}" -Wl,--version-script=fake/exports -o out/unlocked/libcuda.so.1 fake/driver/fake/fake_cuda.c
fi
mode=--dev
[[ $parts != *" release "* ]] || mode=--release
[[ $parts != *" worker "* ]] || { tree; (cd tree; blood build $mode launch.main -o ../out/worker); }
[[ $parts != *" plan "* ]] || { tree; (cd tree; blood build $mode dual.main -o ../out/plan); }
for program in worker plan; do
    [[ -e out/$program ]] || continue
    needed=$(readelf -dW "out/$program" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | sort | xargs)
    echo "$program needs $needed"
    if readelf -dW "out/$program" | grep -E 'RPATH|RUNPATH'; then exit 1; fi
done
[[ ! -e out/plan ]] || ! nm -D --undefined-only out/plan | grep -E ' (cu[A-Z]|k80_)'
(cd out; find . -type f ! -name SHA256SUMS -printf '%P\n' | LC_ALL=C sort | xargs sha256sum | tee SHA256SUMS)
