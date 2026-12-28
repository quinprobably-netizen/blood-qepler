#!/usr/bin/env bash
# Read the 14 signatures from NVIDIA's own CUDA 11.4 header and compare them with abi.txt.
#   abi.sh           compare
#   abi.sh --write   replace abi.txt
# Needs the local CUDA image. The container only prints the header, without a network or a device.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/k80-abi.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
podman run --pull=never --rm --network=none --cap-drop=all --security-opt=no-new-privileges \
  --entrypoint /bin/cat docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04 \
  /usr/local/cuda-11.4/targets/x86_64-linux/include/cuda.h > "$work/cuda.h"
# Plain API names on purpose: the header's own macros must turn them into the exported ones.
cat > "$work/use.c" <<'C'
#include "cuda.h"
_Static_assert(CUDA_VERSION == 11040, "CUDA 11.4");
_Static_assert(CU_DEVICE_ATTRIBUTE_MAX_THREADS_PER_BLOCK == 1, "thread limit");
_Static_assert(CU_DEVICE_ATTRIBUTE_MAX_BLOCK_DIM_X == 2, "block limit");
_Static_assert(CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR == 75, "major");
_Static_assert(CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR == 76, "minor");
_Static_assert(CUDA_SUCCESS == 0, "success");
void *use[] = {cuInit, cuDeviceGet, cuDeviceGetAttribute, cuCtxCreate, cuCtxDestroy,
  cuCtxSynchronize, cuModuleLoadData, cuModuleUnload, cuModuleGetFunction, cuMemAlloc, cuMemFree,
  cuMemcpyHtoD, cuMemcpyDtoH, cuLaunchKernel};
C
env -u SSH_AUTH_SOCK bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc --bind "$work" "$work" \
  --unshare-net --die-with-parent --chdir "$work" \
  /usr/bin/clang -S -emit-llvm -w -o use.ll use.c
{
  echo "# clang's reading of cuda.h from CUDA 11.4.3, sha256 $(sha256sum < "$work/cuda.h" | cut -d' ' -f1)"
  echo "# symbol, result, parameters. ptr covers opaque handles as well as out-parameters."
  python3 -IB "$here/signatures.py" "$work/use.ll" | sort
} > "$work/abi.txt"
if [ "${1:-}" = --write ]; then cp "$work/abi.txt" "$here/abi.txt"; fi
diff "$here/abi.txt" "$work/abi.txt"
echo "abi.txt matches cuda.h"
