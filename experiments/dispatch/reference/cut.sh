#!/usr/bin/env bash
# Cut the Mesa lines upstream.c runs out of a hash-checked tree. Usage: cut.sh NOUVEAU_DIR OUT_DIR
# Each range must begin and end with the text named here, so another version is refused.
set -euo pipefail
src=$1 out=$2
cut_range() { # FILE FROM TO FIRST_TEXT LAST_TEXT NAME
  sed -n "$2,$3p" "$src/$1" > "$out/$6"
  [[ $(head -1 "$out/$6") == "$4" && $(tail -1 "$out/$6") == "$5" ]] || { echo "unexpected text in $1:$2-$3" >&2; exit 1; }
}
cut_range nvc0/nvc0_context.h 112 116 '#define NVC0_CB_USR_INFO(s)         (s << 16)' '#define NVC0_CB_AUX_SIZE            (1 << 16)' cb.inc
cut_range nvc0/nve4_compute.c 36 37 '#define NVA0C0_QMDV00_06_VAL_SET(p,a...) NVVAL_MW_SET((p), NVA0C0, QMDV00_06, ##a)' \
  '#define NVA0C0_QMDV00_06_DEF_SET(p,a...) NVDEF_MW_SET((p), NVA0C0, QMDV00_06, ##a)' macros.inc
cut_range nvc0/nve4_compute.c 585 598 'static inline void' '}' set_cb.inc
cut_range nvc0/nve4_compute.c 624 687 'static void' '}' descriptor.inc
cut_range nvc0/nve4_compute.c 804 818 'static inline void *' '}' place.inc
cut_range nvc0/nve4_compute.c 929 934 '   BEGIN_NVC0(push, NVE4_CP(LAUNCH_DESC_ADDRESS), 1);' '   PUSH_DATA (push, 0);' launch.inc
