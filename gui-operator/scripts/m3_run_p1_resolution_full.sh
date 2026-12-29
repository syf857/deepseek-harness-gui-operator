#!/usr/bin/env bash
# M3 supplemental p1_resolution full 120x3 run, pre-registered 2026-12-29.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_BASE="$ROOT/reports/M3/raw/ablations-real-full"
M2_XEPHYR_SCREEN=2560x1600 M2_WIDTH=2560 M2_HEIGHT=1600 \
M2_CLEAN_STATE=1 M2_WORKERS=2 M2_REPS=3 \
  M2_PERCEPTION_PROFILE=p1_scaffolded M2_TIPS_VERSION=v1 M2_HISTORY_IMAGES=2 \
  M2_TOOL_RESULT_WINDOW=8 M2_COMPRESS_EVERY=8 M2_BUNDLE_ALLOWANCE=6000 \
  M2_SIM_APPROVAL=allowed-once M2_EXPOSURE_PROVIDER=deepseek-official \
  M2_TASK_PROVIDER=deepseek-official M2_TASK_MODEL=deepseek-flash M2_TASK_REAL=1 \
  M2_DRIVER_TIMEOUT_MS=90000 M2_OUT_BASE="$OUT_BASE" \
  bash "$ROOT/scripts/m2_run_parallel.sh" \
  "$ROOT/eval/tasks/m2-fixture/frozen120.jsonl" "real-full-p1_resolution"
