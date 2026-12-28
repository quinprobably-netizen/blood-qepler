#!/usr/bin/env bash
# Blood calls this for a single translation unit or the final link. Keep its
# original object order. Use a fixed public output name in the GNU link map.
set -euo pipefail
trap 'rc=$?; echo "Blood C adapter line $LINENO failed ($rc)" >&2; exit "$rc"' ERR
cc=(/usr/bin/clang --target=x86_64-linux-gnu --sysroot=/work/deb
    --gcc-install-dir=/work/deb/usr/lib/gcc/x86_64-linux-gnu/10)
case ${K80_TARGET-} in emit|launcher) ;; *) exit 64 ;; esac
bad() { echo "unsupported Blood $K80_TARGET compiler recipe: $*" >&2; exit 65; }
case $1 in
    --version) [[ $# == 1 ]] || bad "$@"; exec "${cc[@]}" --version ;;
    -E|-c)
        # Only translation-unit operations. No extra linker options, plugins
        # or LTO. Blood supplies the target, optimisation and dependencies.
        for flag in "$@"; do
            case "$flag" in
                -E|-c|-MD|-MF|-O3|-march=x86-64-v3|-ffp-contract=off|-Wno-override-module|\
                -ffunction-sections|-fdata-sections|-faddrsig|-Werror=frame-larger-than|\
                -fPIC|--target=x86_64-unknown-linux-gnu|-o|--|-Wdate-time|-Wno-error=date-time|\
                -fdiagnostics-show-option|/dev/null|/work/binding/cuda/launch.c|\
                /tmp/.b2-dep.blood-tmp-*/dep-0.d|.blood/store-main/k2-objects/*) ;;
                *) bad "$flag" ;;
            esac
        done
        if [[ ${!#} == /work/binding/cuda/launch.c ]]; then
            cc+=(-fstack-protector-strong -fPIC)
        fi
        exec "${cc[@]}" "$@" ;;
    @*) ;;
    *) bad "$@" ;;
esac
out="/out/$K80_TARGET"
[[ ! -e $out && ! -e $out.map && $2 == -o && $# -ge 3 ]] || bad "$@"
response=${1#@}
pending=$3
shift 3
[[ $response == /work/stage-"$K80_TARGET"/*/.*.rsp && $pending == "${response%.rsp}.tmp" &&
   -s $response && ! -L $response ]] || bad "link response and output"
# Blood 0.0.19's release tail is fixed. Rebuild it without stripping the
# symbol table or opting in to a relocation format new to Debian 12.
tail=(-Wl,--gc-sections -Wl,--build-id=none -Wl,-z,relro,-z,now -Wl,--push-state
      -Wl,--as-needed -lm -Wl,--pop-state -Wl,-z,pack-relative-relocs -Wl,-s)
driver=()
if [[ $K80_TARGET == launcher ]]; then driver=(-L/work/binding/cuda/link -lk80_cuda_link); fi
tail+=("${driver[@]}")
[[ $# == "${#tail[@]}" ]] || bad "$@"
for flag in "${tail[@]}"; do
    [[ $1 == "$flag" ]] || bad "$1"
    shift
done
args=("@/work/$K80_TARGET.rsp" -o "$out" -Wl,--gc-sections "${driver[@]}")
# Release Blood materializes its bundled standard library in a random temp
# directory. Pin the archive bytes and give the linker a stable name for it.
standard=libblood_std-0878c91ae2df892e0424dd970ad1a9965d44af0e72f65f16b2d9a5bc5162a3f7.a
stdhash=5bfc85b0b43260c636874e9cd246630d6ad55b6bc7fc35e8e94b8f3d5b5e45bd
seen=0
index=0
mkdir link-objects
exec 3>"/work/$K80_TARGET.rsp"
while IFS= read -r obj || [[ -n $obj ]]; do
    if [[ $obj =~ ^/tmp/\.blood-std-archive\.blood-tmp-[0-9]+-[0-9]+/[^/]+$ &&
          ${obj##*/} == "$standard" && -f $obj && ! -L $obj && $seen == 0 ]]; then
        cp -- "$obj" libblood_std.a
        printf '%s  libblood_std.a\n' "$stdhash" | sha256sum --check --strict --quiet
        obj=libblood_std.a
        seen=1
    elif [[ ! $obj =~ ^\.blood/store-main/k2-objects/[oc][0-9a-f]{64}\.o$ || ! -f $obj || -L $obj ]]; then
        { echo "Unexpected linker input $obj" >&2; exit 65; }
    else
        # Compiler cache keys can vary with a temporary dependency path.
        # Give the linker a copy named by byte digest and position, never
        # modify a compiler-owned object or normalize a completed map.
        digest=$(sha256sum -- "$obj")
        printf -v slot 'link-objects/%03d-%s.o' "$index" "${digest%% *}"
        cp -- "$obj" "$slot"
        obj=$slot
    fi
    index=$((index+1))
    printf '%s\n' "$obj" >&3
    sha256sum -- "$obj"
done < "$response" > "$out.objects"
exec 3>&-
[[ -s $out.objects ]]
# The workspace with a C dependency can use individual runtime objects.
# Record the real choice in the input list. No new archive is permitted.
if [[ $K80_TARGET == emit ]]; then [[ $seen == 1 ]]; fi
"${cc[@]}" -fuse-ld=bfd -fPIE -pie -Wl,--as-needed "${args[@]}" /work/runtime_symbols.o \
    -Wl,--wrap=dlsym -Wl,-Map,"$out.map" -Wl,-z,relro,-z,now,-z,nopack-relative-relocs \
    -Wl,--build-id=none -lm -lpthread
cp "$out" "$pending"
