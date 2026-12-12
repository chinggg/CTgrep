#!/usr/bin/env bash
# Rebuild the published aggregates from the archival data in a separate directory.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
out=$(realpath -m "${1:?usage: eval/reproduce.sh OUT}")
artifact=c252c1d8d918a27c9f0dda39f0cec4d1146c517c  # artifact-sp27-v1.1
if ! git -C "$root" cat-file -e "$artifact:reproduce" 2>/dev/null; then
  echo 'Missing archived data. Run git fetch origin tag artifact-sp27-v1.1 first.' >&2
  exit 2
fi
if [[ -e "$out/reproduce" ]]; then
  echo "Use a fresh output directory. $out/reproduce already exists." >&2
  exit 2
fi
mkdir -p "$out"
git -C "$root" archive "$artifact" reproduce | tar -xf - -C "$out"
uv run --script "$out/reproduce/reproduce.py"
