#!/bin/bash
# Assemble every *.ptx in a directory to *.cubin with NVIDIA's own assembler. Offline, no GPU.
set -euo pipefail
dir=$(realpath "$1")
podman run --rm --pull=never --network=none --cap-drop=all --security-opt=no-new-privileges \
  -v "$dir:/w:rw" -w /w --entrypoint /bin/bash docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 -ec '
  for p in *.ptx; do ptxas -arch=sm_37 "$p" -o "${p%.ptx}.cubin" 2>&1 | grep -v "^ptxas info" || true; done
  if [ "${1:-}" = dump ]; then for c in *.cubin; do cuobjdump -sass "$c" > "${c%.cubin}.sass"; done; fi' _ "${2:-}"
