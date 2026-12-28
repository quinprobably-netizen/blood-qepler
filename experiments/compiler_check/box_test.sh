#!/usr/bin/env bash
# Look at the box from the inside, then build and run a small program in it.
#   box_test.sh [BOX]     BOX DIR COMMAND... runs a command in a box, default box.sh
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/gpuc-box-test.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cat > "$work/look.sh" <<'INSIDE'
bad=0
no() { echo "FAILED $1"; bad=1; }
# Through every mount, because a directory shown to the box is one.
seen=$(find / -path /proc -prune -o \( -iname 'libcuda*' -o -iname 'cuda*' -o -iname '*nvidia*' -o -iname '*nvcuvid*' -o -iname '*nvoptix*' \) -print 2> /dev/null)
[ -z "$seen" ] || no "$(wc -l <<< "$seen") files of a GPU driver, the first is $(head -1 <<< "$seen")"
[ -z "$(find /proc/driver /dev -iname '*nvidia*' 2> /dev/null)" ] || no "a GPU driver or device"
[ -z "$(find /home /root /mnt /run /etc -mindepth 1 -maxdepth 2 ! -path '/home/build*' 2> /dev/null | head -1)" ] || no "other files of this machine"
[ "$(cut -d: -f1 /proc/net/dev | tail -n +3 | tr -d ' ')" = lo ] || no "a network"
if (: > /usr/written) 2> /dev/null; then no "a system it can write to"; fi
[ -z "${SECRET_OF_THE_CALLER+set}" ] || no "a variable of the caller"
exit $bad
INSIDE
cat > "$work/package.blood" <<< 'Package { name: "small", entry: "small.main" }'
cat > "$work/main.blood" <<'BLOOD'
namespace small

pub fn main() needs { std.sys.Stdio } fails { std.sys.IoError } { std.sys.Stdio.write_out("${6u64 * 7}\n")? }
BLOOD
box=${1:-$here/box.sh}
export SECRET_OF_THE_CALLER=1
"$box" "$work" bash look.sh
"$box" "$work" blood build --release small.main -o ./program
[ "$("$box" "$work" ./program)" = 42 ]
echo "PASS box"
