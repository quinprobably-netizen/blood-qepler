#!/usr/bin/env bash
# Run `blood test` on a disposable copy, inside box.sh.
#   test.sh MADE [blood test options]         MADE holds the two test files of reference/run.sh
#   test.sh MADE --bridge [options]           with the sources of sm37/ and runtime/, only the bridge tests
#   test.sh MADE --emit DIR                   one native test that writes the command's output there
# SRC=dir tests another copy of the sources.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
made=$(realpath "$1"); shift
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/dispatch-test.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp "${SRC:-$here}"/*.blood "$made"/{vectors,launches}_tests.blood "$work/"
out=
case "${1:-}" in
  --bridge)
    shift
    "$here/bridge/collect.sh" "$work"
    set -- -k bridge "$@" ;;
  --emit)
    out=$(realpath "$2"); shift 2
    mkdir "$work/made"
    cat > "$work/files_tests.blood" <<'BLOOD'
namespace dispatch

test "command files" {
    provide { std.sys.Host } {
        for kernel in ["dequant", "offset", "unsigned_weight", "unsigned_offset"] {
            for lanes in ["1", "33", "257", "1024"] {
                for name in ["descriptor", "bank", "methods", "fields"] {
                    std.sys.Fs.write("made/$kernel-$lanes.$name", part([name.clone(), kernel.clone(), lanes.clone()])?.into_vec())?
                }
            }
        }
    }
}
BLOOD
    # The VM cannot write files.
    set -- --engine native -k "command files" "$@" ;;
esac
"$here/box.sh" "$work" -- blood test "$@"
if [ -n "$out" ]; then cp "$work"/made/* "$out/"; fi
