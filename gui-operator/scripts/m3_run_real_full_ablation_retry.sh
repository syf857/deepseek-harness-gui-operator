#!/usr/bin/env bash
# Retry the M3 full configs affected by provider QUOTA errors.
# p0_raw and p1_baseline are valid; p1_no_tips has 40 quota-affected tasks
# (all 3 reps are replaced), p1_history1 had all 360 trials QUOTA and is
# rerun in full.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FULL="$ROOT/eval/tasks/m2-fixture/frozen120.jsonl"
QUOTA_TASKS="/tmp/m3-quota-tasks.jsonl"
BASE="$ROOT/reports/M3/raw/ablations-real-full"
run_config() {
  local id="$1" profile="$2" tips="$3" history="$4" window="$5" compress="$6" allowance="$7" tasks="$8" label="$9"
  M2_CLEAN_STATE=1 M2_WORKERS=2 M2_REPS=3 M2_PERCEPTION_PROFILE="$profile" \
    M2_TIPS_VERSION="$tips" M2_HISTORY_IMAGES="$history" M2_TOOL_RESULT_WINDOW="$window" \
    M2_COMPRESS_EVERY="$compress" M2_BUNDLE_ALLOWANCE="$allowance" \
    M2_SIM_APPROVAL=allowed-once M2_EXPOSURE_PROVIDER=deepseek-official \
    M2_TASK_PROVIDER=deepseek-official M2_TASK_MODEL=deepseek-flash M2_TASK_REAL=1 \
    M2_DRIVER_TIMEOUT_MS=90000 M2_OUT_BASE="$BASE" \
    bash "$ROOT/scripts/m2_run_parallel.sh" "$tasks" "$label" || true
}
run_config p1_no_tips p1_scaffolded off 2 8 8 6000 "$QUOTA_TASKS" "retry-p1_no_tips"
run_config p1_history1 p1_scaffolded v1 1 4 8 6000 "$FULL" "retry-p1_history1"
