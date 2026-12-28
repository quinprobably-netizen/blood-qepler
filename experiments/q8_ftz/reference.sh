#!/usr/bin/env bash
# Reference generation only. Never load the output, link to a driver, or call CUDA.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd -P)
cd "$here/../.."
out=$(realpath -m "${1:?new reference directory}")
[[ ! -e $out && ! -L $out ]]
python3 -IBS "$here/test_sources.py"
mkdir "$out"
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/ftz-ptx.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
export TMPDIR=$work
unset SSH_AUTH_SOCK
for n in 1 2; do
    python3 -IBS "$here/sources.py" "$work/run$n"
    bash experiments/q8/oracle/cuda.sh "$work/run$n" '
        test ! -e /dev/nvidiactl && test ! -e /dev/dri
        /usr/local/cuda/bin/ptxas --version > tools.txt
        for p in *.ptx; do
            /usr/local/cuda/bin/ptxas -arch=sm_37 "$p" -o "${p%.ptx}.cubin"
            /usr/local/cuda/bin/cuobjdump -sass "${p%.ptx}.cubin" > "${p%.ptx}.sass"
        done'
    (cd "$work/run$n"
     sha256sum --strict -c "$OLDPWD/experiments/q8/oracle/reference.sha256"
     sha256sum --quiet --strict -c "$OLDPWD/experiments/q8/slices/reference/reference.sha256"
     sha256sum *.cubin > images.sha256
     [[ $(wc -l <images.sha256) == 18 ]]
     sha256sum *.ptx *.cubin *.sass tools.txt images.sha256 > SHA256SUMS)
done
cmp "$work/run1/SHA256SUMS" "$work/run2/SHA256SUMS"
cp -r "$work/run1/." "$out/"
(cd "$out" && sha256sum --strict --quiet -c SHA256SUMS && sha256sum SHA256SUMS images.sha256)
echo 'PASS nine historical cubins and nine FTZ variants reproduced twice'
