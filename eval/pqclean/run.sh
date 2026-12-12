#!/bin/bash
# clangover on PQClean ML-KEM-768 (clean implementation), seven targets.
#
# PQClean commit ab2623b adds the value barrier that keeps clang from branching on a message
# bit in poly_frommsg ("clangover", Purnal 2024).
#   regress-<target>: base = ab2623b, head = its parent (barrier removed)
#   fix-<target>:     base = parent,  head = ab2623b    (barrier added)
# clang 18 keeps this code branch-free on all seven targets, so every run is expected to exit 0:
# this benchmark checks that CI stays quiet on a real constant-time project, not detection.
# The Makefile builds with -O3; O1, Os and O2 are analyzed in addition.
#
# usage: eval/pqclean/run.sh OUT     (writes OUT/results.tsv)
# Needs clang-18 ($CTGREP_TOOLCHAIN_BIN or PATH) and cross headers (system-wide or $CTGREP_SYSROOT).
set -u
here=$(cd "$(dirname "$0")/../.." && pwd)
out=$(realpath -m "$1")
if [[ -e "$out" ]]; then
  echo "Use a fresh output directory. $out already exists." >&2
  exit 2
fi
cache=${CTGREP_EVAL_CACHE:-$here/.cache}
repo=$cache/pqclean
ctgrep=${CTGREP_BIN:-ctgrep}
cc=${CC:-${CTGREP_TOOLCHAIN_BIN:+$CTGREP_TOOLCHAIN_BIN/}clang-18}
sysroot=${CTGREP_SYSROOT:+--sysroot=$CTGREP_SYSROOT}
if [ ! -d "$repo" ]; then   # clone into a temporary directory and rename: never a partial clone
  mkdir -p "$cache"; tmp=$(mktemp -d "$repo.XXXXXX")
  git clone -q https://github.com/PQClean/PQClean "$tmp/repo" && { mv -T "$tmp/repo" "$repo" 2>/dev/null || true; }
  rm -rf "$tmp"
  [ -d "$repo" ] || { echo "cannot clone PQClean" >&2; exit 2; }
fi
mkdir -p "$out"

run() {  # name target base head
  name=$1 target=$2 base=$3 head=$4
  extra="--target=$target $sysroot"
  CC=$cc "$ctgrep" ci --repo "$repo" --base "$base" --head "$head" --output "$out/$name" --levels O1 Os O2 \
    --build "make -C crypto_kem/ml-kem-768/clean CC=\"\$CC\" EXTRAFLAGS='$extra'" > "$out/$name.log" 2>&1
  rc=$?
  r=$out/$name/report.json
  printf '%s\t%s\texit=%s\tnew=%s\tknown=%s\t%s\n' "$name" "$target" "$rc" "$(jq '.new|length' "$r")" "$(jq .known "$r")" \
    "$(jq -r '[.new[]|"\(.kind) \(.file):\(.line) \(.function) [\(.variant)] \(.instruction)"]|unique|join("; ")' "$r")" \
    >> "$out/results.tsv"
}
export -f run; export out repo ctgrep cc sysroot
for t in x86_64-linux-gnu i686-linux-gnu aarch64-linux-gnu arm-linux-gnueabihf riscv64-linux-gnu mips64-linux-gnuabi64 \
         mipsel-linux-gnu; do
  echo "regress-$t $t ab2623b ab2623b~1"; echo "fix-$t $t ab2623b~1 ab2623b"
done | xargs -P 14 -L 1 bash -c 'run "$0" "$1" "$2" "$3"'
sort "$out/results.tsv"
