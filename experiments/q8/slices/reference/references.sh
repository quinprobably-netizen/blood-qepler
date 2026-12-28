#!/usr/bin/env bash
# Everything NVIDIA's tools make for the slices, in an empty DIR. No Blood code or output, device, pull or network.
#   references.sh DIR
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); d=$(realpath "$1")
python3 -IB "$here/ptx.py" "$d"
if [ -e "$here/reference.sha256" ]; then cp "$here/reference.sha256" "$d/"; fi
env -u SSH_AUTH_SOCK podman run --rm --pull=never --network=none --memory=1000m --cap-drop=all \
    --security-opt=no-new-privileges -v "$d:/w:rw" -w /w --entrypoint /bin/bash \
    docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 -ec '
  ptxas --version | tail -2
  for p in *.ptx; do ptxas -arch=sm_37 "$p" -o "${p%.ptx}.cubin"; cuobjdump -sass "${p%.ptx}.cubin" > "${p%.ptx}.sass"; done
  if [ -e reference.sha256 ]; then sha256sum -c reference.sha256; else sha256sum *.ptx *.cubin; fi'
