#!/usr/bin/env bash
# Everything NVIDIA's tools produce, in an empty DIR. No Blood code or output is involved.
#   references.sh DIR
# q8_panels{2,8}.cubin    ptxas on the two PTX fixtures, checked against reference.sha256
# m*                      wrong kernels for mutants.py
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); d=$(realpath "$1")
cp "$here"/q8_panels{2,8}.ptx "$here/reference.sha256" "$d/"
python3 -IB "$here/mutants.py" write "$d"
"$here/cuda.sh" "$d" '
  ptxas --version | tail -2
  for p in *.ptx; do ptxas -arch=sm_37 "$p" -o "${p%.ptx}.cubin"; cuobjdump -sass "${p%.ptx}.cubin" > "${p%.ptx}.sass"; done
  sha256sum -c reference.sha256'
