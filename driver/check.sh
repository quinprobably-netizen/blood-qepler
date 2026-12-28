#!/usr/bin/env bash
# Build the binding, the smoke program and a fake libcuda.so.1, then test them offline.
#   check.sh             development build, about a minute
#   check.sh --seam      put the session in runtime/ on top of the binding, through seam/
#   check.sh --mutants   break the sources in 13 ways and see that each is noticed
#   check.sh --release   the build we would ship. Run it as: driver/check.sh --release
# SRC=dir tests another copy of this directory. CUBINS=dir adds NAME.cubin files of your own, each
# with its operation (signed-mul, signed-add, unsigned-mul or unsigned-add) in NAME.op.
#
# Everything, compilers included, runs without a network, an SSH agent or device nodes, with every
# installed NVIDIA library masked. Each test program then gets a root of its own that holds the C
# library, the program and the fake, and nothing else. Blood starts with an empty cache, because blood
# 0.0.19 can take the binary of another source from a used one.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/.." && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-driver.XXXXXXXX")
if [ -n "${KEEP:-}" ]; then echo "kept: $work"; else trap 'rm -rf -- "$work"' EXIT; fi
mkdir "$work"/{tmp,cubins,emitter,driver}
src=$(cd "${SRC:-$here}" && pwd -P)
(cd "$src"; cp --parents abi.txt check.py signatures.py workspace.blood cuda/*.{blood,c,h} \
    smoke/*.blood seam/*.blood fake/fake_cuda.c "$work/driver/")
mkdir "$work/launch"
if [[ " $* " == *" --seam "* ]]; then
  cp "$root"/runtime/{launch,session}.blood "$work/driver/seam"/*.blood "$work/launch/"
fi
cp "$root/sm37/"*.blood "$work/emitter/"
cp "$root"/evidence/sm37/{reference.sha256,stub-symbols.txt} "$work/"
if [ -n "${CUBINS:-}" ]; then cp "$CUBINS"/*.{cubin,op} "$work/cubins/"; fi

bash "$root/runtime/box.sh" "$work" /usr/bin/python3 -IB "$work/driver/check.py" "$@"
