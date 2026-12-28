#!/usr/bin/env bash
# The whole offline check. ptxas and cuobjdump run in the pinned container. The Blood build sees only the .blood files.
#   check.sh --dev [KEEP]    development build, a few minutes. Every step except the optimized binary
#   check.sh [KEEP]          the optimized binary too
#   check.sh --sandbox       only test the sandbox itself, a second
# KEEP is a new directory for the images, listings, logs and hashes. No GPU, driver, network or live service.
set -euo pipefail
_k80_nv_mask=()
while IFS= read -r -d '' _p; do _k80_nv_mask+=(--ro-bind /dev/null "$_p"); done < <(
  find /usr/lib /usr/lib64 /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \
    \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' \) -print0 2>/dev/null)
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
here=$(cd "$(dirname "$0")" && pwd); oracle=$here/oracle
mode=--release
case "${1:-}" in
  --sandbox) mode=; shift ;;
  --dev) mode=--dev; shift ;;
esac
[[ $# -le 1 ]] || { echo "usage: check.sh [--dev|--sandbox] [KEEP]" >&2; exit 2; }
mkdir -p "$HOME/.cache/tmp"; work=$(mktemp -d "$HOME/.cache/tmp/q8-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{probe,refs,build,native}

# Everything except the NVIDIA container runs in here: a read-only root, an empty /tmp and /run and so no host sockets, a /dev
# without devices, no network and a clean environment. A step can write only to the directories it binds.
sandbox=(env -i HOME="$HOME" LANG=C.UTF-8 PATH="${BLOOD_DIR:-$HOME/.local/blood}:/usr/bin" bwrap --ro-bind / / --dev /dev "${_k80_nv_mask[@]}" --proc /proc
  --tmpfs /tmp --tmpfs /run --unshare-all --cap-drop ALL --new-session --die-with-parent)
python=(prlimit --as=536870912 python3 -IB)

echo "== does the sandbox hold?"
"${sandbox[@]}" --bind "$work/probe" "$work/probe" bash -c '
  bad() { echo "sandbox: $*"; exit 1; }
  : > "$2/probe/file" || bad "its own directory cannot be written"
  if (: > "$2/refs/file") 2>/dev/null; then bad "a directory that was not bound can be written"; fi
  for f in "$1/check.sh" "$1/oracle/check.py" "$HOME" "$HOME/.cache/tmp"; do test ! -w "$f" || bad "$f can be written"; done
  for f in /dev/nvidia* /dev/dri /dev/kfd /dev/mem /dev/snd /dev/input /run/user /run/systemd; do test ! -e "$f" || bad "$f is visible"; done
  test "$(tail -n +3 /proc/net/dev | cut -d: -f1 | tr -d " ")" = lo || bad "a network interface is visible"
  test -z "${SSH_AUTH_SOCK:-}${DBUS_SESSION_BUS_ADDRESS:-}${WAYLAND_DISPLAY:-}${XDG_RUNTIME_DIR:-}" || bad "host sockets are named"
  grep -q "^CapEff:[[:space:]]*0*$" /proc/self/status || bad "it has capabilities"' _ "$here" "$work"
echo "read-only root, one writable directory, no devices, network, host sockets or capabilities"
if [ -z "$mode" ]; then exit 0; fi

echo "== native Blood build, ${mode#--}"
cp "$here"/*.blood "$work/build/"
(cd "$work/build" && sha256sum ./*.blood) > "$work/native/source.sha256"
(cd "$here" && sha256sum check.sh oracle/* ../../validation/panels.py) > "$work/native/oracle.sha256"
systemd-run --user --scope -q -p MemoryMax=1500M \
  "${sandbox[@]}" --bind "$work/build" "$work/build" --bind "$work/native" "$work/native" --chdir "$work/build" bash -ec '
  export TMPDIR="$PWD" HOME="$PWD/home" XDG_CACHE_HOME="$PWD/home/cache" BLOOD_NO_VERDICT_CACHE=1 RAYON_NUM_THREADS=2
  mkdir -p "$XDG_CACHE_HOME"
  blood --version; blood check
  # Nothing calls the launch planner until there is a launcher. Any other finding fails.
  blood lint > lint.txt 2>&1 || true
  if grep -vE "^q8\.(blocks|plan): warning lint\[unwired_export\]" lint.txt || test "$(wc -l < lint.txt)" != 2; then
    echo "unexpected lint result"; exit 1
  fi
  echo "lint: the 2 expected findings, no others"
  blood test --engine vm; blood test --engine native "$1"
  blood build "$1" q8.main -o ./emit
  for n in 2 8; do ./emit q8_panels$n > ../native/q8_panels$n.cubin; ./emit q8_panels$n | cmp - ../native/q8_panels$n.cubin; done
  refuse() {
    rc=0; ./emit "$@" > refused || rc=$?
    test "$rc" = 2 && test ! -s refused || { echo "accepted $# arguments: $*"; exit 1; }
  }
  refuse; refuse ""; refuse q8_panels3; refuse Q8_PANELS2; refuse dequant; refuse q8_panels2 q8_panels8; refuse "q8_panels2 "
  rc=0; ./emit q8_panels2 > /dev/full || rc=$?; test "$rc" = 1
  echo "7 other requests: status 2, no bytes. Full disk: status 1"
  sha256sum ./emit' _ "$mode"

echo "== NVIDIA references, no Blood involved"
"$oracle/references.sh" "$work/refs"
echo "== checker regressions"
"${sandbox[@]}" "${python[@]}" "$oracle/test_regressions.py" "$work/refs" -v
echo "== can the checker fail?"
"${sandbox[@]}" --bind "$work/refs" "$work/refs" "${python[@]}" "$oracle/mutants.py" judge "$work/refs" > "$work/native/mutants.log" 2>&1 ||
  { grep BAD "$work/native/mutants.log" || tail -5 "$work/native/mutants.log"; exit 1; }
grep " each " "$work/native/mutants.log"; tail -1 "$work/native/mutants.log"
echo "== native Blood images: their own words, compared with cuobjdump's listing and run by the interpreter"
"$oracle/cuda.sh" "$work/native" 'for n in 2 8; do cuobjdump -sass q8_panels$n.cubin > q8_panels$n.sass; done'
for n in 2 8; do
  "${sandbox[@]}" "${python[@]}" "$oracle/check.py" image "$work/native/q8_panels$n.cubin" "$work/native/q8_panels$n.sass" $n
  "${sandbox[@]}" "${python[@]}" "$oracle/check.py" same "$work/native/q8_panels$n.cubin" "$work/refs/q8_panels$n.cubin"
done
(cd "$here" && sha256sum -c --quiet "$work/native/oracle.sha256") || { echo "the oracle changed during the check"; exit 1; }
(cd "$work/native" && sha256sum q8_panels{2,8}.cubin)
if [ $# = 1 ]; then mkdir "$1"; cp "$work"/native/* "$1/"; fi
echo "PASSED, ${mode#--} build"
