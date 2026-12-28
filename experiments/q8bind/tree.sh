#!/usr/bin/env bash
# Copy the build inputs into an empty DIR, by name. Nothing that isn't listed here takes part.
#   tree.sh DIR
#   tree.sh --list       only their names, from the project root
# SRC=dir takes another copy of this directory, Q8=dir another copy of experiments/q8.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
binding=(cu_abi.h cuda.blood launch.c package.blood)
# Not main.blood and slices/main.blood: they ask for the whole host, which Blood gives only to a program's own package
# and never to one it depends on. Not q8's tests either, which run in their own lane.
q8=(graph.blood image.blood launch.blood package.blood prove.blood schedule.blood shape.blood slices/admit.blood slices/slice.blood)
own=(steps.sh two.sh faults.sh
  bind/{package,run,geometry,image,rows,meet,serve,fault}.blood bind/launch.c bind/{host,run,serve}_tests.blood
  fake/{package,fake,inputs,main}.blood fake/fake_q8.c worker/{package,main}.blood link/{package,main}.blood
  forge/{names.txt,calls.txt,expected,surface.txt})
if [ "$1" = --list ]; then
  printf '%s\n' "${binding[@]/#/driver/cuda/}" "${q8[@]/#/experiments/q8/}" "${own[@]/#/experiments/q8bind/}"
  exit
fi
(cd "$root" && sha256sum --strict --quiet -c "$here/borrowed.sha256")
copy() { local from=$1 to=$2; shift 2; for f; do install -D "$from/$f" "$to/$f"; done; }
copy "$root/driver/cuda" "$1/driver/cuda" "${binding[@]}"
copy "${Q8:-$root/experiments/q8}" "$1/experiments/q8" "${q8[@]}"
copy "${SRC:-$here}" "$1/experiments/q8bind" "${own[@]}"
