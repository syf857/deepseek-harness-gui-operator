#!/usr/bin/env bash
# M4 command-profile real-VLM paired slice. Graphic P1 side is reused from M2's
# real-frozen120-w2 (same 8 tasks x3); this runs the command side only.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
M4_CLEAN_STATE=1 M4_REPS=3 M4_LIMIT=0 \
  M4_TASK_PROVIDER=deepseek-official M4_TASK_MODEL=deepseek-flash M4_TASK_REAL=1 \
  M4_DRIVER_TIMEOUT_MS=90000 \
  M4_OUT_DIR="$ROOT/reports/M4/raw/command-real-p1slice" \
  bash "$ROOT/scripts/m4_run_command.sh" command-real-p1slice \
  "$ROOT/eval/ablations/m3/frozen-slice8.jsonl"
