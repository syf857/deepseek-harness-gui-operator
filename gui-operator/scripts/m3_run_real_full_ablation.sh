#!/usr/bin/env bash
# M3 full real-VLM ablation additions on the frozen 120-task set.
# The P1/scaffolded baseline is the M2 real 120x3 run; this script runs the
# three genuinely new configurations, 120 tasks x 3 reps each.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TASK_FILE="$ROOT/eval/tasks/m2-fixture/frozen120.jsonl"
BASE="$ROOT/reports/M3/raw/ablations-real-full"
mkdir -p "$BASE"
run_config() {
  local id="$1" profile="$2" tips="$3" history="$4" window="$5" compress="$6" allowance="$7"
  M2_CLEAN_STATE=1 M2_WORKERS=2 M2_REPS=3 M2_PERCEPTION_PROFILE="$profile" \
    M2_TIPS_VERSION="$tips" M2_HISTORY_IMAGES="$history" M2_TOOL_RESULT_WINDOW="$window" \
    M2_COMPRESS_EVERY="$compress" M2_BUNDLE_ALLOWANCE="$allowance" \
    M2_SIM_APPROVAL=allowed-once M2_EXPOSURE_PROVIDER=deepseek-official \
    M2_TASK_PROVIDER=deepseek-official M2_TASK_MODEL=deepseek-flash M2_TASK_REAL=1 \
    M2_DRIVER_TIMEOUT_MS=90000 M2_OUT_BASE="$BASE" \
    bash "$ROOT/scripts/m2_run_parallel.sh" "$TASK_FILE" "real-full-$id" || true
}
run_config p0_raw p0_raw v1 2 8 8 6000
run_config p1_no_tips p1_scaffolded off 2 8 8 6000
run_config p1_history1 p1_scaffolded v1 1 4 8 6000
