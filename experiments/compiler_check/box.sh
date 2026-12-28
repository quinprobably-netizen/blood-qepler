#!/usr/bin/env bash
# Run a command offline in DIR, which is /work inside and the only place that keeps what it writes.
#   box.sh DIR COMMAND...
# The box starts empty. It gets the tools named below with the libraries they load, what clang needs to
# link a program, and the Blood toolchain. Nothing else of the machine is there, so no GPU library, no
# device, no other file of the home directory, no network and no variable of the caller. MODE and ONLY of
# steps.sh pass. box_test.sh looks at it from the inside.
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
export LC_ALL=C
dir=$(realpath "${1:?}"); shift; [ $# -gt 0 ]
blood=$(realpath "${BLOOD_DIR:-$HOME/.local/blood}")
tools=(bash basename cat chmod clang cmp cp cut dirname env find grep head ld.lld mkdir mktemp mv python3 rm sed sha256sum sort stat tail tee timeout touch tr uniq wc)
gcc=$(dirname "$(gcc -print-file-name=crtbegin.o)")
python=$(/usr/bin/python3 -Ic 'import sysconfig; print(sysconfig.get_path("stdlib"))')
mounts=()
show() { mounts+=(--ro-bind "$(realpath "$1")" "${2:-$1}"); }
files=()
for t in "${tools[@]}"; do files+=("/usr/bin/$t"); show "/usr/bin/$t"; done
# clang starts itself again under its own name. Blood looks for ld.lld and falls back to a linker that
# refuses a workspace of several packages.
show "$(realpath /usr/bin/clang)"
for f in {S,}crt1.o crti.o crtn.o libc.so libc_nonshared.a libm.so libmvec.so.1; do show "$(realpath -s "$(gcc -print-file-name="$f")")" "/usr/lib/$f"; done
# Every library by the name it is asked for, the loader included.
while read -r lib; do show "$lib" "/usr/lib/$(basename "$lib")"; done < <(ldd "${files[@]}" "$blood/blood" "$python"/lib-dynload/*.so "$gcc/libgcc_s.so" /usr/lib/libm.so.6 2> /dev/null | grep -oE '/[^ ]+\.so[^ ]*' | grep -vE ':$|/lib-dynload/' | sed 's|^/lib64/|/usr/lib/|; s|^/lib/|/usr/lib/|' | sort -u)
mkdir -p "$HOME/.cache/tmp"
own=$(mktemp -d "$HOME/.cache/tmp/gpuc-box.XXXXXXXX")
trap 'rm -rf -- "$own"' EXIT
mkdir "$own"/{home,tmp}
keep=(); for name in MODE ONLY; do [ -z "${!name+set}" ] || keep+=(--setenv "$name" "${!name}"); done
prlimit --core=0 /usr/bin/bwrap --unshare-all --die-with-parent --new-session --clearenv \
  "${mounts[@]}" --ro-bind "$gcc" "$(realpath "$gcc")" --ro-bind "$python" "$python" --ro-bind "$blood" /opt/blood \
  --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 --dev /dev --proc /proc --tmpfs /proc/driver \
  --bind "$dir" /work --bind "$own/home" /home/build --bind "$own/tmp" /tmp --remount-ro / --chdir /work \
  --setenv HOME /home/build --setenv TMPDIR /tmp --setenv LC_ALL C --setenv PATH /opt/blood:/usr/bin \
  --setenv BLOOD_CC /usr/bin/clang --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv RAYON_NUM_THREADS 3 "${keep[@]}" -- "$@"
