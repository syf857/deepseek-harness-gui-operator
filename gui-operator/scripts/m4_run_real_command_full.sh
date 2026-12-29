#!/usr/bin/env bash
# M4 full real-VLM command-profile run on the frozen 120-task set (P1/scaffolded
# graphic side is the M2 real 120x3 baseline; this is the command side).
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
M4_CLEAN_STATE=1 M4_REPS=3 M4_LIMIT=0 \
  M4_TASK_PROVIDER=deepseek-official M4_TASK_MODEL=deepseek-flash M4_TASK_REAL=1 \
  M4_DRIVER_TIMEOUT_MS=90000 \
  M4_OUT_DIR="$ROOT/reports/M4/raw/command-real-frozen120" \
  bash "$ROOT/scripts/m4_run_command.sh" command-real-frozen120 \
  "$ROOT/eval/tasks/m2-fixture/frozen120.jsonl"
