#!/usr/bin/env bash
# Copy the build inputs into an empty DIR, by name. Nothing that isn't listed here takes part.
#   tree.sh DIR
#   tree.sh --list       only their names, from the workspace root
# SRC=dir takes another copy of this directory. The borrowed files are compared with borrowed.sha256 first.
# BORROWED=dir has other versions of borrowed files, under their own names and compared with nothing. Only for mutants.py.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
borrowed=(driver/abi.txt driver/cuda/{cu_abi.h,cuda.blood,launch.c,package.blood} driver/fake/fake_cuda.c
  experiments/swap/reference/check.py experiments/swap/{graph,image,isa,main,package,program}.blood
  experiments/dispatch/{limits,descriptor}.blood experiments/swap/launch/{image,launch,package,session}.blood experiments/swap/launch/abi/launch.c)
own=(tree.sh steps.sh judge.py binary.py abi.txt own.txt borrowed.sha256 fake/{fake.patch,exchange.h} bind/{package,run,fault,claims,canonical}.blood
  worker/{package,main}.blood worker/stop.c probe/{package,main}.blood probe/latch.c)
if [ "$1" = --list ]; then printf '%s\n' "${borrowed[@]}" "${own[@]/#/experiments/swapbind/}"; exit; fi
(cd "$root" && sha256sum --strict --quiet -c "$here/borrowed.sha256")
[ "$(printf '%s\n' "${borrowed[@]}" | LC_ALL=C sort)" = "$(sed 's/^[^ ]*  //' "$here/borrowed.sha256" | LC_ALL=C sort)" ]
for f in "${borrowed[@]}"; do from=$root/$f; [ ! -e "${BORROWED:-/dev/null}/$f" ] || from=$BORROWED/$f; install -D -m 600 "$from" "$1/${f/#experiments\/swap\/reference/swap_check}"; done
for f in "${own[@]}"; do install -D "${SRC:-$here}/$f" "$1/experiments/swapbind/$f"; done
