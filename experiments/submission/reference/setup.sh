#!/usr/bin/env bash
# Compare the command words with Mesa's, and the fence with nouveau's. MESA=dir holds mesa-22.3.6, KERNEL=dir is Linux 7.4-rc7.
#   setup.sh COMMANDS STACK STACK_BYTES UNITS CODE DESCRIPTOR FENCE SUBMISSION      hex, COMMANDS is a file
# Exactly one word may differ: Mesa flushes constants, we also flush code.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
ours=$(realpath "$1"); shift
tree=$(realpath "${MESA:?name the folder that holds mesa-22.3.6}")
(cd "$tree" && sha256sum --strict --quiet -c "$here/../../dispatch/reference/upstream.sha256")
kernel=$(realpath "${KERNEL:?name the folder of Linux 7.4-rc7}")
(cd "$kernel" && sha256sum --strict --quiet -c "$here/nouveau.sha256")
driver=$kernel/drivers/gpu/drm/nouveau
nouveau=$tree/mesa-22.3.6/src/gallium/drivers/nouveau
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/submission-reference.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{pipe,nvif}
cp "$here"/{setup,fence}.c "$work/"
cp "$here/push.h" "$work/nouveau_winsys.h"
touch "$work/nouveau_buffer.h" "$work/pipe/p_defines.h"
cut_lines() { sed -n "$1,$2p" "$nouveau/nvc0/nve4_compute.c" > "$work/$3.inc"; }
cut_lines 90 135 bind
cut_lines 147 156 table
cut_lines 213 214 flush
cut_lines 929 934 launch
# The ranges have to begin and end where we think.
head -1 "$work/bind.inc" | grep -q 'NV01_SUBCHAN_OBJECT'; tail -1 "$work/bind.inc" | grep -q '0x400 : 0x300'
head -1 "$work/table.inc" | grep -q 'obj_class >= NVF0_COMPUTE_CLASS'; tail -1 "$work/table.inc" | grep -q '^   }$'
head -1 "$work/flush.inc" | grep -q 'NVE4_CP(FLUSH)'; tail -1 "$work/flush.inc" | grep -q 'FLUSH_CB'
head -1 "$work/launch.inc" | grep -q 'LAUNCH_DESC_ADDRESS'; tail -1 "$work/launch.inc" | grep -q 'PUSH_DATA (push, 0);'
sed -n 34,55p "$driver/nvc0_fence.c" > "$work/fence.inc"
head -2 "$work/fence.inc" | tail -1 | grep -q '^nvc0_fence_emit32('; tail -1 "$work/fence.inc" | grep -q '^}$'
# What push.h wants from the rest of nouveau.
echo 'struct nvif_mem { int unused; };' > "$work/nvif/mem.h"
touch "$work/nvif/printf.h"
cp "$ours" "$work/ours"
"$here/../box.sh" "$work" "$nouveau" "$driver" -- bash -euc '
  cc -std=gnu11 -Wall -Werror -I. -I"$1" -I"$1/nvc0" setup.c -o setup
  cc -std=gnu11 -Wall -Werror -I. -I"$2/include" fence.c -o fence
  shift 2
  ./setup "${@:1:5}" > mesa
  ./fence "${@:6}" > nouveau
  test "$(stat -c %s nouveau)" = 24
  cat nouveau >> mesa
  test "$(stat -c %s mesa)" = "$(stat -c %s ours)"
  cmp -l ours mesa > differ || true
  # Byte 357 is the lowest byte of word 89, the data of FLUSH.
  test "$(cat differ)" = "357   1   0"
  echo "$(($(stat -c %s mesa) / 4)) words equal Mesa'"'"'s and, from word 96, nouveau'"'"'s, but for the code flush in word 89"
' _ "$nouveau" "$driver" "$@"
