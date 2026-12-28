#!/usr/bin/env bash
# Run the checks of every folder on a clean copy (development tests, release builds for check programs). No GPU, network or NVIDIA software.
#
#   ./test.sh                 everything that needs only Blood, clang, Python and bubblewrap, 10 to 30 minutes
#   ./test.sh NAME...         only these steps, or all steps of a group such as `driver`
#   ./test.sh --cuda          also the comparisons with ptxas, in the CUDA 11.4.3 container through podman
#   ./test.sh --campaigns     also the campaigns of planted bugs, hours
#   ./test.sh --list          the steps with their commands
#
# BLOOD_DIR   the unpacked Blood 0.0.19. By default the folder of `blood` on PATH, else ~/.local/blood
# MESA        a folder with the unpacked mesa-22.3.6. Then dispatch and submission also run Mesa's own code
# KERNEL      an unpacked Linux 7.4-rc7. With MESA, submission also compares its commands with Mesa's and nouveau's own code
# LOGS        a new folder that keeps the output of every step. Without it only that of failed steps is printed
#
# The two drills with real processes, pairrun and pairq8, each have a check that fails now and then on a busy
# machine: a request is refused as it should be, but for another reason than the one expected. Run such a step once more.
#
# The copy, a home folder of its own and everything the steps write lie in one new folder below ~/.cache/tmp, removed at
# the end. The last lines say what passed, what failed, what needs a tool that is missing, and what was left out.
set -uo pipefail
umask 022
here=$(cd "$(dirname "$0")" && pwd)

# name | what it needs beyond the basics: cuda, campaign, systemd, or cuda,systemd | command, from the root of the copy
steps() { cat <<'STEPS'
links | | python3 -IB check-links.py
packages | | python3 -IB check-packages.py
lock | | python3 -IB check-lock.py && python3 -IB check-lock.py --selftest
sm37/check | | sm37/check.sh
sm37/command-line | | sm37/check-cli.sh
sm37/names | | validation/check-names.sh
checker/selftest | | python3 -IB checker/check.py selftest
checker/native | | checker/native.sh sm37
checker/images | | validation/check-images.sh
driver/check | | driver/check.sh
driver/seam | | driver/check.sh --seam
driver/mutants | | driver/check.sh --mutants
runtime/check | | runtime/check.sh
runtime/abi | | runtime/abi/check.sh
runtime/kill | | runtime/kill/check.sh --record && runtime/kill/check.sh
supervision/tests | | supervision/check.sh
supervision/drill | | supervision/run.sh > "$TMPDIR/events.jsonl"; rc=$?; tail -c 700 "$TMPDIR/events.jsonl"; (exit $rc)
compiler/main | | MODE= experiments/compiler/check.sh main
compiler/path | | MODE= experiments/compiler/check.sh path
compiler/bridge | | MODE= experiments/compiler/check.sh bridge
compiler/box | | experiments/compiler_check/box_test.sh && experiments/compiler_check/box_changes.sh
controlflow/check | | experiments/controlflow/check.sh dev --no-changes
globals/check | | experiments/globals/check.sh
swap/check | | experiments/swap/check.sh --dev
swap/recorder | | experiments/swap/launch/abi/check.sh
swap/checker | | python3 -IB experiments/swap/reference/check.py selftest experiments/swap/reference/swap.cubin
swapbind/check | | MIB=2900 LIMIT=900 experiments/swapbind/test.sh "$HOME/.cache/tmp/swapbind"
q8/tests | | experiments/q8/test.sh
q8/slices | systemd | experiments/q8/slices/test.sh
q8/images | systemd | mkdir "$TMPDIR/made" && experiments/q8/slices/test.sh --emit "$TMPDIR/made" && python3 -IB experiments/q8/slices/verify.py images "$TMPDIR/made" && python3 -IB experiments/q8/slices/verify.py mutants "$TMPDIR/made" | tail -3
q8/independent | | python3 -IB experiments/q8/independent/challenge.py --selftest
q8bind/check | | MIB=2900 LIMIT=900 experiments/q8bind/test.sh "$TMPDIR/q8bind"
q8_ftz/tests | | python3 -IB experiments/q8_ftz/test_sources.py && python3 -IB experiments/q8_ftz/test_modes.py
q8_fused/check | | experiments/q8_fused/check.sh
dual/check | | experiments/dual/check.sh
dispatch/check | systemd | experiments/dispatch/check.sh
submission/check | systemd | experiments/submission/check.sh
pairrun/tests | | experiments/pairrun/pairrun.sh tests "$HOME/.cache/tmp/pair"
pairrun/drill | | experiments/pairrun/pairrun.sh build "$HOME/.cache/tmp/pair" && PATIENCE=900 experiments/pairrun/pairrun.sh drill "$HOME/.cache/tmp/pair"
pairq8/drill | | experiments/pairq8/check.sh drill --dev 0
pairq8/hangs | | experiments/pairq8/check.sh drill --dev 1
validation/tests | | validation_tests
sm37/ptxas | cuda | sm37/compare-vm.sh && sm37/compare-names.sh
driver/abi | cuda | driver/abi.sh
q8/ptxas | cuda,systemd | experiments/q8/compare.sh && experiments/q8/check.sh --dev
q8/slices-ptxas | cuda,systemd | experiments/q8/slices/check.sh
q8_ftz/ptxas | cuda | experiments/q8_ftz/reference.sh "$TMPDIR/ftz" && python3 -IB experiments/q8_ftz/modes.py "$TMPDIR/ftz" "$TMPDIR/ftz/images.sha256" | tail -5
validation/attributes | cuda | python3 -IBS validation/dispatch/attributes.py .
compiler/large | campaign | MODE= experiments/compiler/check.sh large
compiler/changes | campaign | compiler_changes
controlflow/changes | campaign | experiments/controlflow/check.sh dev
swapbind/campaign | campaign | python3 -IB experiments/swapbind/mutants.py "$HOME/.cache/tmp/swapbind-mutants"
submission/campaign | campaign | submission_campaign
q8bind/mutants | campaign | experiments/q8bind/mutants.py
pairrun/mutants | campaign | experiments/pairrun/pairrun.sh build "$HOME/.cache/tmp/pair-m" && PATIENCE=900 experiments/pairrun/pairrun.sh mutants "$HOME/.cache/tmp/pair-m"
pairq8/mutants | campaign | experiments/pairq8/check.sh control && experiments/pairq8/check.sh mutants 0 1
STEPS
}

validation_tests() { (cd validation && python3 -B -m unittest test_panels test_pointwise) && (cd validation/dispatch && python3 -B -m unittest test_attributes test_layout test_mesa test_policy); }
compiler_changes() {
  bash experiments/compiler_check/stage.sh "$TMPDIR/changes" || return 1
  MODE= experiments/compiler_check/box.sh "$TMPDIR/changes" python3 -IB changes.py control &&
    MODE= experiments/compiler_check/box.sh "$TMPDIR/changes" python3 -IB changes.py 0 1
}
submission_campaign() {
  mkdir "$HOME/.cache/tmp/campaign" && experiments/submission/collect.sh "$HOME/.cache/tmp/campaign/inputs" &&
    cp experiments/submission/campaign.py "$HOME/.cache/tmp/campaign/" || return 1
  local part
  for part in control explorations program "0 1"; do
    LIMIT=7200 experiments/submission/box.sh "$HOME/.cache/tmp/campaign" -- python3 -IB campaign.py $part || return 1
  done
}

cuda=; campaigns=; wanted=()
for arg; do
  case $arg in
    --cuda) cuda=1 ;;
    --campaigns) campaigns=1 ;;
    --list) steps | sed -E 's/ \| ([a-z,]*) ?\| /\t\1\t/' | column -t -s $'\t' 2>/dev/null || steps; exit 0 ;;
    -*) sed -n '2,19p' "$0" | cut -c3- >&2; exit 64 ;;
    *) wanted+=("$arg") ;;
  esac
done
chosen() { # NAME
  [ ${#wanted[@]} = 0 ] && return 0
  local w; for w in "${wanted[@]}"; do [ "$1" != "$w" ] && [[ $1 != "${w%/}"/* ]] || return 0; done
  return 1
}
for w in "${wanted[@]}"; do cut -d' ' -f1 <(steps) | grep -qE "^${w%/}(/|$)" || { echo "no step $w" >&2; exit 64; }; done

BLOOD_DIR=$(bash "$here/find-blood.sh") || exit $?
export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"
for tool in clang ld.lld python3 bwrap gcc patch; do command -v $tool > /dev/null || { echo "$tool is missing" >&2; exit 69; }; done
[ -z "${MESA:-}" ] || export MESA=$(realpath "$MESA")
[ -z "${KERNEL:-}" ] || export KERNEL=$(realpath "$KERNEL")
has_systemd=; if systemd-run --user --scope -q true 2> /dev/null; then has_systemd=1; fi
image=docker.io/nvidia/cuda:11.4.3-devel-ubuntu20.04
has_cuda=; if command -v podman > /dev/null && podman image exists "$image" 2> /dev/null; then has_cuda=1; fi

case "$(realpath -m -- "$HOME/.cache/tmp")" in
  /tmp|/tmp/*) echo "test.sh: \$HOME/.cache/tmp resolves below /tmp, which the sandboxes replace with a fresh tmpfs; set HOME outside /tmp" >&2; exit 64 ;;
esac
mkdir -p "$HOME/.cache/tmp" || exit 1
user=$HOME
work=$(mktemp -d "$HOME/.cache/tmp/k80-test.XXXXXXXX") || exit 1
[ -n "$work" ] || exit 1
trap 'chmod -R u+rwX "$work" 2>/dev/null; rm -rf -- "$work"' EXIT
mkdir "$work/source" "$work/logs"
(cd "$here" && tar -cf - --exclude=./.git .) | tar -xf - -C "$work/source"
cp -a "$work/source" "$work/tree"
[ -z "${LOGS:-}" ] || { mkdir "$LOGS" && LOGS=$(realpath "$LOGS"); } || exit 64
passed=() failed=() missing=() left=()
while IFS='|' read -r name needs command <&3; do
  name=${name% } needs=${needs// /} command=${command# }
  chosen "$name" || continue
  case $needs in
    cuda | cuda,systemd) [ -n "$cuda" ] || { left+=("$name"); continue; }; [ -n "$has_cuda" ] || { missing+=("$name: podman with $image"); continue; }
      [ "$needs" = cuda ] || [ -n "$has_systemd" ] || { missing+=("$name: systemd-run --user"); continue; } ;;
    campaign) [ -n "$campaigns" ] || { left+=("$name"); continue; } ;;
    systemd) [ -n "$has_systemd" ] || { missing+=("$name: systemd-run --user"); continue; } ;;
  esac
  # A home, a cache and a store for every step. Blood 0.0.19 can return the object of another source from a shared one.
  # podman finds its images only through the real home folder.
  own=$work/home-${name//\//-}
  mkdir -p "$own/.cache/tmp" "$own/tmp"
  home=$own; [[ $needs != cuda* ]] || home=$user
  log=$work/logs/${name//\//-}.log
  began=$SECONDS
  (cd "$work/tree" && HOME=$home TMPDIR=$own/tmp XDG_CACHE_HOME=$own/.cache eval "$command") > "$log" 2>&1 < /dev/null
  rc=$?
  if [ $rc = 0 ]; then passed+=("$name"); echo "ok      $name, $((SECONDS - began)) s"; else
    failed+=("$name"); echo "FAILED  $name, status $rc, $((SECONDS - began)) s"; tail -40 "$log" | sed 's/^/    /'
  fi
  [ -z "${LOGS:-}" ] || cp "$log" "$LOGS/"
  chmod -R u+rwX "$own" 2>/dev/null; rm -rf -- "$own"
done 3< <(steps)

# The checks must leave the sources alone.
if ! diff -r --exclude=.blood "$work/source" "$work/tree" > "$work/changed"; then failed+=("sources-unchanged"); head -20 "$work/changed"; fi
show() { local title=$1; shift; echo "$title: $#"; [ $# = 0 ] || printf '  %s\n' "$@"; }
echo
show "passed" "${passed[@]}"
show "failed" "${failed[@]}"
show "not run, a tool is missing" "${missing[@]}"
show "left out, see --cuda and --campaigns" "${left[@]}"
[ -n "${MESA:-}" ] || echo "MESA is not set, so dispatch used Mesa's stored answers and submission skipped its comparisons with it."
[ -n "${KERNEL:-}" ] || echo "KERNEL is not set, so submission did not compare its commands with Mesa's and nouveau's code."
[ ${#failed[@]} = 0 ]
