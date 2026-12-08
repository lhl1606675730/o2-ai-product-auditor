#!/usr/bin/env bash
# 容器入口：构建规则产物 → 对 /inputs/tasks.jsonl 推理 → /outputs/predictions.jsonl
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
OUT="${OUT_DIR:-/outputs}"
RULES="${RULES:-$ROOT/data/sample_rules.jsonl}"
CONFIG="${CONFIG:-$ROOT/data/config.sample.json}"
INPUT="${INPUT:-/inputs/tasks.jsonl}"

export PYTHONPATH="$ROOT/src:$ROOT/vendor:$ROOT/plugins${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$OUT"

echo "[1/2] build rules -> $OUT/build"
python -m o2audit.cli build --rules "$RULES" --config "$CONFIG" --out "$OUT/build"

echo "[2/2] infer $INPUT -> $OUT/predictions.jsonl"
python -m o2audit.cli infer \
  --input "$INPUT" \
  --artifacts "$OUT/build" \
  --out "$OUT/predictions.jsonl" \
  --reader "${O2_READER:-vlm}"

echo "done: $OUT/predictions.jsonl"
