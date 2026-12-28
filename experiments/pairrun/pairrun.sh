#!/usr/bin/env bash
# Two simulated dies, two processes, one result. No GPU and no NVIDIA library is involved anywhere.
#
#   pairrun.sh build DIR              compile everything from the pinned inputs into the new directory DIR
#   pairrun.sh run DIR ENTRY OUT      one request, published into the new directory OUT. LIMIT=seconds, 5 by default
#   pairrun.sh drill DIR [GROUP...]   the tests, each against what must happen. LOG=file keeps the records.
#                                     CLOCK_BOOTTIME is 1000 s ahead there, as if the machine had slept
#   pairrun.sh tests DIR              the Blood packages' own tests and lint, in a scratch copy below DIR
#   pairrun.sh mutants DIR [NAME...]  break one rule at a time and see that the drill notices
#
# DIR and OUT have to be below ~/.cache/tmp. Remove them when done. PAIR=dir takes another copy of this directory.
#
# Compilers and tests run in bwrap: own user, PID, network, IPC and mount namespaces, an empty home and cache, at most
# 512 MiB of data a process, one compiler at a time. While requests run there are no device nodes at all, and the
# workers' own boxes hold only the C library, the program, the fake library, the image and a directory for its log.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
umask 077
here=$(cd "$(dirname "$0")" && pwd -P)
root=$(cd "$here/../.." && pwd -P)
pair=$(realpath -e -- "${PAIR:-$here}")
mkdir -p "$HOME/.cache/tmp"; scratch=$(realpath -e -- "$HOME/.cache/tmp")
usage() { sed -n '2,/^#$/!d; s/^# \{0,1\}//p' "$0" | head -3 >&2; grep '^#   pairrun.sh' "$0" | cut -c5- >&2; exit 64; }
below() { local path; path=$(realpath -m -- "$1"); [[ $path == "$scratch"/* ]] || { echo "$1 is not below $scratch" >&2; exit 64; }; echo "$path"; }
[[ $# -ge 2 ]] || usage
verb=$1 dir=$(below "$2")
shift 2

# Linux checks for exactly one byte before handing a crash to a collector. A hard zero stays.
core=1
[[ $(prlimit --core --noheadings --raw --output HARD) != 0 ]] || core=0
caps=(--data=536870912 --core=$core:$core)
mask=()
while IFS= read -r -d '' path; do mask+=(--ro-bind /dev/null "$path"); done < <(
    find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' \
        -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' -o -name nvcc -o -name ptxas \) -print0 2>/dev/null)
system=(--ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 "${mask[@]}")

# compile WORK COMMAND...
compile() {
    local work=$1
    shift
    timeout -k 5 "${PATIENCE:-115}" prlimit "${caps[@]}" env -i PATH=/usr/bin bwrap --unshare-all --die-with-parent --new-session \
        --cap-drop ALL --clearenv "${system[@]}" --dev /dev --proc /proc --tmpfs /tmp \
        --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" /work --chdir /work \
        --setenv PATH /opt/blood:/usr/bin --setenv HOME /work/home --setenv XDG_CACHE_HOME /work/home/cache --setenv TMPDIR /tmp \
        --setenv LC_ALL C --setenv BLOOD_CC /usr/bin/clang --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv BLOOD_JOBS 1 \
        --setenv BLOOD_THREADS 1 --setenv BLOOD_WORKERS 1 "$@"
}

# lay WORK: the sources. Those of other folders are compared with frozen.sha256 first.
lay() {
    local file
    (cd "$root" && sha256sum --strict --quiet -c "$here/frozen.sha256")
    mkdir -p "$1"/{home/cache,frozen,pair,out}
    while read -r _ file; do install -D -m 600 "$root/$file" "$1/frozen/$file"; done < "$here/frozen.sha256"
    cp -r "$pair"/{blood,fake.patch,build.sh} "$1/pair/"
}

# perform LAB BUILD OUT COMMAND...: the parent is PID 1 of a namespace that holds nothing but its own children
perform() {
    local lab=$1 build=$2 out=$3
    shift 3
    timeout -k 5 "${PATIENCE:-115}" prlimit "${caps[@]}" env -i PATH=/usr/bin "${asleep[@]}" bwrap --unshare-all --die-with-parent --new-session \
        --as-pid-1 --cap-drop ALL --clearenv "${system[@]}" --proc /proc --size 67108864 --tmpfs /tmp --ro-bind "$lab" /lab --ro-bind "$build" /build \
        --bind "$out" /out --chdir /tmp --setenv TMPDIR /tmp --setenv LC_ALL C "${faults[@]}" /usr/bin/python3 -IBS "$@" </dev/null
}

# laboratory LAB: what the parent and the drill read
laboratory() {
    mkdir -p "$1/frozen/validation"
    cp "$pair"/{parent.py,drill.py,impostor.py,request.json} "$1/"
    (cd "$root" && sha256sum --strict --quiet -c "$here/frozen.sha256")
    cp "$root/validation/pointwise.py" "$1/frozen/validation/"
    cp "$here/pointwise.sha256" "$1/frozen/"
}

faults=() asleep=()
case $verb in
build)
    [[ ! -e $dir && ! -L $dir ]] || { echo "$dir exists" >&2; exit 64; }
    work=$(mktemp -d "$scratch/k80-pairrun-build.XXXXXXXX")
    trap 'rm -rf -- "$work"' EXIT
    lay "$work"
    compile "$work" bash pair/build.sh "$@"
    mv -T -- "$work/out" "$dir"
    ;;
run)
    [[ $# == 2 ]] || usage
    out=$(below "$2")
    mkdir -- "$out"
    lab=$(mktemp -d "$scratch/k80-pairrun-lab.XXXXXXXX")
    trap 'rm -rf -- "$lab"' EXIT
    laboratory "$lab"
    for name in FAULT PCI SALT FLIP SKIP SHORT; do [[ ! -v FAKE_CUDA_$name ]] || { v=FAKE_CUDA_$name; faults+=(--setenv "$v" "${!v}"); }; done
    perform "$lab" "$dir" "$out" /lab/parent.py "$1" "${LIMIT:-5}" /out
    ;;
drill)
    lab=$(mktemp -d "$scratch/k80-pairrun-lab.XXXXXXXX")
    trap 'rm -rf -- "$lab"' EXIT
    mkdir "$lab"/{in,out}
    laboratory "$lab/in"
    asleep=(unshare --user --map-current-user --time --boottime 1000)
    status=0
    perform "$lab/in" "$dir" "$lab/out" /lab/drill.py "$@" || status=$?
    [[ -z ${LOG:-} || ! -e $lab/out/records.jsonl ]] || cp -- "$lab/out/records.jsonl" "$LOG"
    exit $status
    ;;
tests)
    work=$(mktemp -d "$scratch/k80-pairrun-build.XXXXXXXX")
    trap 'rm -rf -- "$work"' EXIT
    lay "$work"
    compile "$work" bash pair/build.sh tests
    ;;
mutants)
    PAIR=$pair exec /usr/bin/python3 -IB "$here/mutants.py" "$0" "$dir" "$@"
    ;;
*) usage ;;
esac
