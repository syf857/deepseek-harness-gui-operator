#!/usr/bin/env bash
# M4 command-profile runner. Restricted target-command API only; no GUI/DSH
# graphic tools, no host shell tool. The target is the same closed-world fixture
# snapshot used by the paired graphic profile.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="${1:-m4-command}"
TASK_FILE="${2:?task file}"
DISPLAY_ID="${M4_DISPLAY:-:99}"
OUT_DIR="${M4_OUT_DIR:-$ROOT/reports/M4/raw/command-$LABEL}"
PORT="${M4_PORT:-3098}"
mkdir -p "$OUT_DIR"
if [ "${M4_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR"/* 2>/dev/null || true
fi
CONTROL_SOCK="/tmp/m4-target-${LABEL}-$$.sock"
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" "$OUT_DIR/command-trials.jsonl" "$OUT_DIR/command-summary.json" "$CONTROL_SOCK"
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen 1280x800 -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
fi
pkill -f "eval/tasks/m2-fixture/target_app.py --instance $LABEL" 2>/dev/null || true
DISPLAY="$DISPLAY_ID" GUI_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
  GUI_TARGET_READY="$OUT_DIR/target-ready" GUI_TARGET_RESET="$OUT_DIR/target-reset" \
  GUI_TARGET_CONTROL="$CONTROL_SOCK" \
  python3 "$ROOT/eval/tasks/m2-fixture/target_app.py" --instance "$LABEL" > "$OUT_DIR/target-app.log" 2>&1 &
target_pid=$!
for _ in $(seq 1 80); do [ -f "$OUT_DIR/target-ready" ] && [ -S "$CONTROL_SOCK" ] && break; sleep 0.1; done
(
  cd "$ROOT"
  env DISPLAY="$DISPLAY_ID" \
    M2_SIM_ENABLED=1 M4_COMMAND_MODE=1 M2_SIM_APPROVAL=allowed-once \
    M2_DRIVER_ENABLED=0 M4_DRIVER_ENABLED=1 \
    M4_TASK_FILE="$TASK_FILE" M4_REPS="${M4_REPS:-3}" M4_LIMIT="${M4_LIMIT:-0}" \
    M4_OUT="$OUT_DIR/command-trials.jsonl" M4_SUMMARY="$OUT_DIR/command-summary.json" \
    M4_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" M4_TARGET_RESET="$OUT_DIR/target-reset" \
    M4_TARGET_CONTROL="$CONTROL_SOCK" M4_DRIVER_TIMEOUT_MS="${M4_DRIVER_TIMEOUT_MS:-45000}" \
    M4_DRIVER_DELAY_MS="${M4_DRIVER_DELAY_MS:-1500}" \
    M4_TASK_PROVIDER="${M4_TASK_PROVIDER:-m2sim}" M4_TASK_MODEL="${M4_TASK_MODEL:-m2-sim-policy}" \
    M4_TASK_REAL="${M4_TASK_REAL:-0}" \
    dsh --profile command-dev --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
kill "$target_pid" 2>/dev/null || true
rm -f "$CONTROL_SOCK"
wait "$target_pid" 2>/dev/null || true
echo "label=$LABEL rc=$rc"
exit "$rc"
