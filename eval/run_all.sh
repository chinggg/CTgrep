#!/usr/bin/env bash
# The default checks use the shipped sources and reference tables.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "${1:?usage: eval/run_all.sh OUT}")
mkdir -p "$out"
"${PYTHON:-python3}" "$here/groundtruth/replay.py" --out "$out/groundtruth" --jobs "${JOBS:-8}" \
  | tee "$out/groundtruth.txt"
"$here/adversarial/run.sh" "$out/adversarial"
