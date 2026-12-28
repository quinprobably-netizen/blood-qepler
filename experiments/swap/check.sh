#!/usr/bin/env bash
# Native tests of the three packages, a build of the emitter, then the independent checker on it.
#   check.sh         optimized, a heavy build
#   check.sh --dev   the same without optimizing, much quicker
# No CUDA toolkit, driver, device or network. NVIDIA's file is only compared with what the program wrote.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
mode=${1:---release}; [ "$mode" = --release ] || [ "$mode" = --dev ]
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/swap-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{emit,launch,abi,tmp}
cp "$here"/*.blood "$here/blood-lint.json" "$work/emit/"
cp "$here"/launch/*.blood "$work/launch/"
# The recorder package compiles the launch sources and tests again, next to its two C files. Its package.blood goes last.
cp "$here"/launch/*.blood "$work/abi/"
cp "$here"/launch/abi/*.{blood,c} "$work/abi/"
cp "$root/driver/cuda/cu_abi.h" "$here"/reference/{check.py,reference.sha256,swap.cubin} "$work/"
cat > "$work/inside.sh" <<'IN'
set -euo pipefail
grep ' swap.cubin$' reference.sha256 | sha256sum -c
blood --version; clang --version | head -1
for f in launch recorder; do clang -std=c11 -Wall -Wextra -Wpedantic -Werror -fsyntax-only -include ./cu_abi.h abi/$f.c; done
echo "both C files agree with driver/cuda/cu_abi.h"
for p in abi launch emit; do
  # A cache of its own for each package. Blood 0.0.19 can take another source's binary from a shared one.
  export HOME="$PWD/home-$p"; export XDG_CACHE_HOME="$HOME/cache"; mkdir -p "$XDG_CACHE_HOME"
  echo "== $p"; (cd "$p"; blood check; blood lint; blood test --engine native "$MODE" --timeout 180)
done
(cd emit; blood build "$MODE" swap.main -o ../program)
sha256sum program
./program swap | cmp - swap.cubin && echo "the program writes the reference"
python3 -IB check.py emit ./program swap.cubin
IN
# Masks installed NVIDIA libraries. The namespace has no device nodes and sees neither the checkout nor the home directory.
masks=()
while IFS= read -r -d '' f; do masks+=(--ro-bind /dev/null "$f"); done < <(
  find /usr/lib /usr/lib64 /usr/lib32 /usr/local/lib /usr/bin -maxdepth 1 -type f \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
bwrap --clearenv --unshare-all --new-session --die-with-parent --ro-bind /usr /usr --symlink usr/bin /bin \
  --symlink usr/lib /lib --symlink usr/lib /lib64 "${masks[@]}" --dev /dev "${_k80_nv_mask[@]}" --proc /proc \
  --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" "$work" --bind "$work/tmp" /tmp --chdir "$work" \
  --setenv PATH /opt/blood:/usr/bin --setenv LC_ALL C --setenv TMPDIR /tmp --setenv BLOOD_CC /usr/bin/clang \
  --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv MODE "$mode" bash inside.sh
echo "swap check passed, ${mode#--} build"
