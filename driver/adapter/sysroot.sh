#!/usr/bin/env bash
# Build an isolated link target from five Debian packages. No package hooks.
# Run in the build sandbox with the package directory read-only.
set -euo pipefail
umask 077
pins="$(cd -- "$(dirname -- "$0")" && pwd -P)/bullseye.txt"
pkg=$(cd -- "${1:?usage: sysroot.sh PACKAGES NEW_ROOT}" && pwd -P)
mkdir -- "${2:?no destination}"
dst=$(cd -- "$2" && pwd -P)
cd "$pkg"
sha256sum --strict --quiet -c "$pins"
while read -r hash file; do
    [[ $hash =~ ^[a-f0-9]{64}$ && $file =~ ^[a-z0-9][a-zA-Z0-9_+.-]+_amd64\.deb$ ]]
    [[ -f "$file" && ! -L "$file" ]]
    parts=()
    if [[ $file == libgcc-10-dev_* ]]; then
        # Optional sanitizers in this package point at other, absent packages.
        # Clang identifies a GCC install by crtbegin.o even for a PIE link.
        parts=(./usr/lib/gcc/x86_64-linux-gnu/10/{crtbegin.o,crtbeginS.o,crtendS.o,libgcc.a,libgcc_eh.a,libgcc_s.so})
    fi
    if command -v bsdtar >/dev/null; then
        bsdtar -xOf "$file" data.tar.xz |
            bsdtar -xJf - -C "$dst" --no-same-owner --no-same-permissions "${parts[@]}"
    else
        # Minimal Debian builder. Read only the data member, never maintainer scripts.
        dpkg-deb --fsys-tarfile "$file" |
            tar -xf - -C "$dst" --no-same-owner --no-same-permissions "${parts[@]}"
    fi
done < "$pins"
# Absolute library links in Debian packages assume / is the target machine.
# A link inside the sysroot must never resolve to a file in the build host.
cd "$dst"
while IFS= read -r -d '' path; do
    target=$(readlink "$path")
    if [[ $target == /* ]]; then
        [[ $target == /lib/x86_64-linux-gnu/* ]]
        ln -sfn -- "$(realpath -ms --relative-to="$(dirname "$path")" ".$target")" "$path"
    fi
    [[ "$(realpath -e "$path")" == "$dst/"* ]] || { echo "Unresolved link $path" >&2; exit 1; }
done < <(find ./lib ./lib64 ./usr/lib -type l -print0)
test -f lib64/ld-linux-x86-64.so.2
test -f usr/lib/x86_64-linux-gnu/Scrt1.o
test -f usr/lib/gcc/x86_64-linux-gnu/10/crtbeginS.o
