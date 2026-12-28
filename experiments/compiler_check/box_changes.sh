#!/usr/bin/env bash
# Show more of the machine in a copy of box.sh. box_test.sh has to notice it, for the expected reason.
#   box_changes.sh     about 5 s
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/gpuc-box-changes.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
old='"${mounts[@]}" --ro-bind'
[ "$(grep -cF -- "$old" "$here/box.sh")" = 1 ]
noticed() {  # MORE REASON
  local text rc=0; text=$(< "$here/box.sh")
  printf '%s\n' "${text/"$old"/"\"\${mounts[@]}\" $1 --ro-bind"}" > "$work/box.sh"
  chmod +x "$work/box.sh"
  bash "$here/box_test.sh" "$work/box.sh" > "$work/log" 2>&1 || rc=$?
  if [ "$rc" = 0 ] || [ "$(grep -c '^FAILED ' "$work/log")" != 1 ] || ! grep -q "^FAILED .*$2" "$work/log"; then echo "AGAINST $1"; cat "$work/log"; exit 1; fi
  echo "NOTICED $1 | $(grep '^FAILED ' "$work/log")"
}
noticed "--ro-bind /etc/passwd /etc/passwd" "other files of this machine"
if compgen -G '/usr/lib/libcuda*' > /dev/null; then noticed "--ro-bind /usr/lib /usr/lib" "files of a GPU driver"; else echo "SKIPPED --ro-bind /usr/lib /usr/lib, no GPU driver here"; fi
echo "PASS box changes"
