#!/usr/bin/env bash
# Locate the unpacked Blood 0.0.19 directory (holding `blood` and `std-store/`).
# Search order: BLOOD_DIR, then `blood` on PATH (resolved through symlinks), then ~/.local/blood.
# Prints the directory path on stdout; exits 69 with a clear message if missing or not 0.0.19.
# Hint: the verified Linux x86-64 v0.0.19 `blood` binary has SHA-256
#   64eca06fd298496edcc7b99600f6f7dbee20939b64cfa46b2c255155e76c573d
# (not enforced here so other builds of 0.0.19 still work).
set -euo pipefail

die() { echo "find-blood.sh: $*" >&2; exit 69; }

dir=
if [ -n "${BLOOD_DIR:-}" ]; then
    if [ -f "$BLOOD_DIR" ]; then
        die "BLOOD_DIR ($BLOOD_DIR) is a file; set it to the directory containing 'blood' and 'std-store/'"
    fi
    [ -d "$BLOOD_DIR" ] || die "BLOOD_DIR ($BLOOD_DIR) does not exist"
    [ -x "$BLOOD_DIR/blood" ] || die "no executable 'blood' in BLOOD_DIR ($BLOOD_DIR)"
    dir=$(realpath -e -- "$BLOOD_DIR")
elif found=$(command -v blood 2>/dev/null); then
    dir=$(dirname "$(realpath -e -- "$found")")
    [ -x "$dir/blood" ] || die "resolved '$found' to '$dir', but '$dir/blood' is not executable"
elif [ -n "${HOME:-}" ] && [ -x "$HOME/.local/blood/blood" ]; then
    dir=$(realpath -e -- "$HOME/.local/blood")
else
    die "Blood 0.0.19 not found (checked BLOOD_DIR, 'blood' on PATH, and ~/.local/blood). Install Blood 0.0.19 or set BLOOD_DIR to its unpacked directory."
fi

ver=$("$dir/blood" --version 2>&1) || die "'$dir/blood --version' failed: $ver"
case "$ver" in
    *0.0.19*) ;;
    *) die "expected Blood 0.0.19 (5e13f0cd), found '$ver' in $dir (set BLOOD_DIR to Blood 0.0.19)" ;;
esac

printf '%s\n' "$dir"
