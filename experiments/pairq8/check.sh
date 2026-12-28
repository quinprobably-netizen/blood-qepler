#!/usr/bin/env bash
# Run campaign.py in a disposable copy, without network, devices or NVIDIA libraries, and in a PID namespace of its own.
#   check.sh drill --dev|--release PART    PART is 0, 1 or all
#   check.sh control
#   check.sh mutants SHARD OF | NAME...
set -euo pipefail
if [ -z "${K80_BLOOD_OK:-}" ] || [ "${K80_BLOOD_OK:-}" != "${BLOOD_DIR:-}" ]; then BLOOD_DIR=$(bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../../find-blood.sh") || exit $?; export BLOOD_DIR K80_BLOOD_OK="$BLOOD_DIR" PATH="$BLOOD_DIR:$PATH"; fi
umask 077
[ $# -gt 0 ] || { sed -n '3,5p' "$0" >&2; exit 64; }
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
mkdir -p "$HOME/.cache/tmp"
work=$(mktemp -d "$HOME/.cache/tmp/pairq8-check.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work"/{home,tmp,tree}
# The files that inputs.sha256 names. Two of them lie elsewhere in the project.
while read -r _ file; do
  case $file in
    campaign.py) from=experiments/pairq8/campaign.py ;;
    validation/manifest.json) from=experiments/q8/independent/manifest.json ;;
    *) from=$file ;;
  esac
  mode=600; [ ! -x "$root/$from" ] || mode=700
  install -D -m $mode "$root/$from" "$work/tree/$file"
done < "$here/inputs.sha256"
(cd "$work/tree" && sha256sum --strict --quiet -c "$here/inputs.sha256")
cp "$here/inputs.sha256" "$work/tree/"
mask=()
while IFS= read -r -d '' path; do mask+=(--ro-bind /dev/null "$path"); done < <(
  find /usr/lib /usr/bin /usr/lib32 /usr/local/lib -maxdepth 4 -type f \( -name 'libcuda*.so*' -o -name 'libnvidia*.so*' \
    -o -name 'libnvcuvid.so*' -o -name 'nvidia-*' -o -name nvcc -o -name ptxas \) -print0 2>/dev/null)
prlimit --core=0:0 env -i PATH=/usr/bin bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL --clearenv \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib /lib64 "${mask[@]}" --dev /dev --proc /proc \
  --ro-bind "${BLOOD_DIR:-$HOME/.local/blood}" /opt/blood --bind "$work" /work --chdir /work/tree \
  --setenv PATH /opt/blood:/usr/bin --setenv HOME /work/home --setenv TMPDIR /work/tmp --setenv LC_ALL C --setenv BLOOD_CC /usr/bin/clang \
  --setenv BLOOD_NO_VERDICT_CACHE 1 --setenv RAYON_NUM_THREADS 2 \
  python3 -IB campaign.py "$@" </dev/null
