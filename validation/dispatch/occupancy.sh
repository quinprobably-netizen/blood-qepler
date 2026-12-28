#!/usr/bin/env bash
# The header stays in the local image.
set -euo pipefail
umask 077
image=docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04
source=$(cd "$(dirname "$0")" && pwd -P)
mkdir -p "$HOME/.cache/tmp"; scratch=$(realpath -e "$HOME/.cache/tmp")
work=$(mktemp -d "$scratch/gk210-occupancy.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
[[ $# == 1 && ! -e $1 && ! -L $1 && $(realpath -m "$1") == "$scratch/"* ]]
env -u SSH_AUTH_SOCK podman run --rm --pull=never --network=none --read-only --cap-drop=all \
  --security-opt=no-new-privileges --memory=384m --entrypoint /bin/bash \
  -v "$source/occupancy.cpp:/input.cpp:ro" -v "$work:/work:rw" -w /work -e TMPDIR=/work "$image" -euo pipefail -c '
  test ! -e /dev/nvidiactl && test ! -e /dev/dri
  echo "54184a88b244309cc3569c5e3a23334e3b0c8f119bdf32c0a5fea9ce8898bd15  /usr/local/cuda/include/cuda_occupancy.h" | sha256sum -c -
  g++ -std=c++14 -I/usr/local/cuda/include /input.cpp -o oracle
  readelf -Wd oracle > dependencies
  if grep -Ei "libcuda|libnvidia" dependencies; then exit 1; fi
  ./oracle > decisions
'
env -i PATH=/usr/bin bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL \
  --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib /lib64 --dev /dev --proc /proc \
  --ro-bind "$source/policy.py" /policy.py --ro-bind "$work/decisions" /decisions \
  -- /usr/bin/python3 -IBS /policy.py /decisions
mv -Tn "$work/decisions" "$1"
test ! -e "$work/decisions"
