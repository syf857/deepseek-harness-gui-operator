#!/usr/bin/env bash
# M3 pre-registered frozen-slice ablation runner. Simulated policy only; it
# validates M3 configuration/budget/context plumbing and creates a cost/outcome
# report without claiming real-VLM capability.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SLICE="$ROOT/eval/ablations/m3/frozen-slice8.jsonl"
BASE_OUT="$ROOT/reports/M3/raw/ablations"
LOG="$ROOT/reports/M3/ablations/access-log.jsonl"
mkdir -p "$BASE_OUT" "$(dirname "$LOG")"
printf '{"ts":"%s","event":"batch_start","slice":"%s","workers":2,"reps":3}\n' "$(date -Iseconds)" "$SLICE" >> "$LOG"
run_config() {
  local id="$1" profile="$2" tips="$3" history="$4" window="$5" compress="$6" allowance="$7"
  M2_CLEAN_STATE=1 M2_WORKERS=2 M2_REPS=3 M2_PERCEPTION_PROFILE="$profile" \
    M2_TIPS_VERSION="$tips" M2_HISTORY_IMAGES="$history" M2_TOOL_RESULT_WINDOW="$window" \
    M2_COMPRESS_EVERY="$compress" M2_BUNDLE_ALLOWANCE="$allowance" \
    M2_SIM_APPROVAL=allowed-once M2_EXPOSURE_PROVIDER=m2sim \
    M2_DRIVER_TIMEOUT_MS=90000 M2_OUT_BASE="$BASE_OUT" \
    bash "$ROOT/scripts/m2_run_parallel.sh" "$SLICE" "$id" || true
  printf '{"ts":"%s","event":"config_finished","config":"%s"}\n' "$(date -Iseconds)" "$id" >> "$LOG"
}
run_config p1_baseline p1_scaffolded v1 2 8 8 6000
run_config p0_raw p0_raw v1 2 8 8 6000
run_config p1_no_tips p1_scaffolded off 2 8 8 6000
run_config p1_history1 p1_scaffolded v1 1 4 8 6000
printf '{"ts":"%s","event":"batch_finished"}\n' "$(date -Iseconds)" >> "$LOG"
