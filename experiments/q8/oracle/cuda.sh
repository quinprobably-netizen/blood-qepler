#!/usr/bin/env bash
# NVIDIA side only. Runs CMD in the pinned CUDA 11.4.3 image with DIR as /w. No pull, network or device.
#   cuda.sh DIR CMD
set -euo pipefail
exec env -u SSH_AUTH_SOCK podman run --rm --pull=never --network=none --memory=1500m --cap-drop=all \
    --security-opt=no-new-privileges -v "$(realpath "$1"):/w:rw" -w /w --entrypoint /bin/bash \
    docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 -ec "$2"
