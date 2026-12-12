#!/bin/bash
# Scan the paper's libraries and compare with what the original, patched-LLVM CTgrep recorded.
#
# Each library of libs.tsv is checked out at the paper's commit and scanned with clang 18 at
# O0, O1, O2, O3, Ofast, Os and Oz:
#   <lib>-X8664-levels   x86-64
#   <lib>-X8664-cmov     x86-64 with -mllvm --x86-cmov-converter-force-all, the flag behind most
#                        findings of the paper (Table 6)
#   bearssl-AArch64-levels, bearssl-RISCV-levels   cross builds
# compare.py then counts how many rows of expected/ are found again (see eval/README.md).
#
# usage: eval/libraries/run.sh OUT [lib ...]     (default: all libraries; about 25 minutes on 48 cores)
# Needs clang-18 ($CTGREP_TOOLCHAIN_BIN or PATH), autotools with libtool, the Python packages jsonschema and
# jinja2 (mbedTLS generates sources with them), and for the cross builds target headers (system-wide or
# $CTGREP_SYSROOT). Clones go to $CTGREP_EVAL_CACHE (default .cache/).
set -u
here=$(cd "$(dirname "$0")/../.." && pwd)
out=$(realpath -m "$1"); shift
if [[ -e "$out" ]]; then
  echo "Use a fresh output directory. $out already exists." >&2
  exit 2
fi
cache=${CTGREP_EVAL_CACHE:-$here/.cache}
ctgrep=${CTGREP_BIN:-ctgrep}
cc=${CC:-${CTGREP_TOOLCHAIN_BIN:+$CTGREP_TOOLCHAIN_BIN/}clang-18}
sysroot=${CTGREP_SYSROOT:+--sysroot=$CTGREP_SYSROOT}
mkdir -p "$out" "$cache"

scan() {  # name commit url configure build config extra-flags
  name=$1 commit=$2 url=$3 configure=$4 build=$5 config=$6 extra=$7
  if [ ! -d "$cache/$name" ]; then   # clone into a temporary directory and rename: never a partial clone
    tmp=$(mktemp -d "$cache/$name.XXXXXX")
    git clone -q "$url" "$tmp/repo" && { mv -T "$tmp/repo" "$cache/$name" 2>/dev/null || true; }
    rm -rf "$tmp"
  fi
  src=$out/src/$name-$config
  git -c advice.detachedHead=false clone -q --shared "$cache/$name" "$src" && git -C "$src" checkout -q --detach "$commit" || return
  [ "$name" = bearssl ] && sed -i '/^CC = /d; /^CFLAGS = /d' "$src/conf/Unix.mk"   # as the paper artifact does
  EXTRA=$extra "$ctgrep" scan -C "$src" -o "$out/$name-$config" --cc "$cc" --levels O0 O1 O2 O3 Ofast Os Oz \
    --configure "$configure" --build "$build" > "$out/$name-$config.log" 2>&1
  echo "$name-$config: exit $? $(sed -n 2p "$out/$name-$config.log")"
}

grep -v '^#' "$here/eval/libraries/libs.tsv" | while IFS=$'\t' read -r name commit url configure build; do
  [ $# -eq 0 ] || [[ " $* " == *" $name "* ]] || continue
  scan "$name" "$commit" "$url" "$configure" "$build" X8664-levels "" &
  scan "$name" "$commit" "$url" "$configure" "$build" X8664-cmov "-mllvm --x86-cmov-converter-force-all" &
  if [ "$name" = bearssl ]; then
    scan "$name" "$commit" "$url" "$configure" "$build" AArch64-levels "-target aarch64-linux-gnu $sysroot" &
    scan "$name" "$commit" "$url" "$configure" "$build" RISCV-levels "-target riscv64-linux-gnu $sysroot" &
  fi
  wait
done
"${PYTHON:-python3}" "$here/eval/libraries/compare.py" "$out" | tee "$out/compare.txt"
