#!/bin/bash
# Run `ctgrep ci` on real libsodium commits (cases.tsv) and record each exit status.
#
# usage: CC=<compiler> eval/libsodium/run.sh OUT [all|ordinary] [parallel]
#   all       every case in cases.tsv (default)
#   ordinary  the 16 ordinary commits and the injected regression
# Writes OUT/results.tsv (name, base, head, exit, new, notes, known, seconds, new findings)
# and keeps each run under OUT/runs/<name>. The upstream repository is cloned once into
# $CTGREP_EVAL_CACHE (default: .cache/ in the repository).
set -u
here=$(cd "$(dirname "$0")/../.." && pwd)
out=$(realpath -m "$1") which=${2:-all} par=${3:-6}
if [[ -e "$out" ]]; then
  echo "Use a fresh output directory. $out already exists." >&2
  exit 2
fi
cache=${CTGREP_EVAL_CACHE:-$here/.cache}
upstream=$cache/libsodium
ctgrep=${CTGREP_BIN:-ctgrep}
export CC=${CC:-${CTGREP_TOOLCHAIN_BIN:+$CTGREP_TOOLCHAIN_BIN/}clang-18}
clone_once() {  # url dir: clone into a temporary directory and rename, so parallel runs never see a partial clone
  [ -d "$2" ] && return
  mkdir -p "$(dirname "$2")"
  tmp=$(mktemp -d "$2.XXXXXX")
  git clone -q "$1" "$tmp/repo" && { mv -T "$tmp/repo" "$2" 2>/dev/null || true; }
  rm -rf "$tmp"
  [ -d "$2" ] || { echo "cannot clone $1" >&2; exit 2; }
}
clone_once https://github.com/jedisct1/libsodium "$upstream"
mkdir -p "$out/logs"

run() {
  name=$1 base=$2 head=$3
  repo=$out/repos/$name
  git clone -q --shared "$upstream" "$repo" 2>/dev/null
  if [ "$head" = inject ]; then
    git -C "$repo" checkout -q --detach "$base"; head=$(python3 "$here/eval/libsodium/inject.py" "$repo")
  fi
  start=$(date +%s)
  "$ctgrep" ci --repo "$repo" --base "$base" --head "$head" \
    --output "$out/runs/$name" --configure './autogen.sh -sb && ./configure --disable-shared' --build 'make -j8' \
    > "$out/logs/$name.log" 2>&1
  rc=$?
  r=$out/runs/$name/report.json
  printf '%s\t%s\t%s\t%s\tnew=%s\tnotes=%s\tknown=%s\t%ss\t%s\n' "$name" "$base" "$head" "$rc" "$(jq '.new|length' $r)" \
    "$(jq '.notes|length' $r)" "$(jq .known $r)" $(( $(date +%s)-start )) \
    "$(jq -r '[.new[]|"\(.kind) \(.file):\(.line) \(.function) <- \(.introduced_by)"]|join("; ")' $r)" >> "$out/results.tsv"
  rm -rf "$repo"
}
export -f run; export out here upstream ctgrep
: > "$out/results.tsv"
cases() {
  grep -v '^#' "$here/eval/libsodium/cases.tsv" | if [ "$which" = ordinary ]; then grep -Ev '^(fwd|rev)-'; else cat; fi
}
cases | xargs -P "$par" -L 1 bash -c 'run "$0" "$1" "$2"'
sort "$out/results.tsv"
