#!/usr/bin/env bash
# M2 product-path simulated-policy evidence runner.
# Uses the real DSH session-controller, the real Host tool/Safety/Approval path,
# the real sidecar/WAL/input path, and a local deterministic policy provider.
# Human approval/control UI is simulated per the M2 task note.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
TASK_FILE="${1:-$ROOT/eval/tasks/m2-fixture/dev20.jsonl}"
LABEL="${2:-dev20}"
REPS="${M2_REPS:-3}"
LIMIT="${M2_LIMIT:-0}"
DISPLAY_ID="${M2_DISPLAY:-:99}"
OUT_DIR="${M2_OUT_DIR:-$ROOT/reports/M2/raw/$LABEL}"
PATCH_ARGS=()
if [ -n "${M2_DSH_PATCH:-}" ]; then PATCH_ARGS=(--patch "$M2_DSH_PATCH"); fi
PORT="${M2_PORT:-3097}"
mkdir -p "$OUT_DIR"
if [ "${M2_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR/blobs" "$OUT_DIR/ledger.sqlite3" "$OUT_DIR/ledger.sqlite3-wal" "$OUT_DIR/ledger.sqlite3-shm"     "$OUT_DIR/approvals.jsonl" "$OUT_DIR/host-audit.jsonl" "$OUT_DIR/control-requests.jsonl"     "$OUT_DIR/exposure.jsonl" "$OUT_DIR/environment-attachments.jsonl" "$OUT_DIR/emergency.token"     "$OUT_DIR/emergency.socket-path" "$OUT_DIR/emergency.sock" 2>/dev/null || true
fi
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" \
  "$OUT_DIR/trials.jsonl" "$OUT_DIR/trials-summary.json" "$OUT_DIR/driver.log"

# Isolated display. The user's live display :1 is used only to host Xephyr,
# never as an input target.
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen "${M2_XEPHYR_SCREEN:-1280x800}" -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do
    if DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then break; fi
    sleep 0.1
  done
fi
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  echo "isolated display $DISPLAY_ID did not start" >&2
  exit 1
fi

pkill -f "eval/tasks/m2-fixture/target_app.py --instance $LABEL" 2>/dev/null || true
sleep 0.2
DISPLAY="$DISPLAY_ID" \
  GUI_TARGET_FULLSCREEN="${M2_TARGET_FULLSCREEN:-0}" \
  GUI_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
  GUI_TARGET_READY="$OUT_DIR/target-ready" \
  GUI_TARGET_RESET="$OUT_DIR/target-reset" \
  python3 "$ROOT/eval/tasks/m2-fixture/target_app.py" --instance "$LABEL" > "$OUT_DIR/target-app.log" 2>&1 &
target_pid=$!
ready=0
for _ in $(seq 1 60); do
  if [ -f "$OUT_DIR/target-ready" ]; then ready=1; break; fi
  sleep 0.1
done
if [ "$ready" != 1 ]; then
  echo "M2 target did not become ready" >&2
  kill "$target_pid" 2>/dev/null || true
  exit 1
fi

(
  cd "$ROOT"
  env DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_WIDTH="${M2_WIDTH:-1280}" GUI_OPERATOR_HEIGHT="${M2_HEIGHT:-800}" \
    GUI_OPERATOR_SIDECAR_PYTHON="$PY" \
    GUI_OPERATOR_DATA_DIR="$OUT_DIR" \
    GUI_OPERATOR_PERCEPTION_PROFILE="${M2_PERCEPTION_PROFILE:-p1_scaffolded}" \
    GUI_OPERATOR_OCR_MAX_ITEMS=200 \
    GUI_OPERATOR_EXPOSURE_PROVIDER="${M2_EXPOSURE_PROVIDER:-m2sim}" \
    GUI_OPERATOR_TIPS_VERSION="${M2_TIPS_VERSION:-v1}" \
    GUI_OPERATOR_HISTORY_IMAGES="${M2_HISTORY_IMAGES:-2}" \
    GUI_OPERATOR_TOOL_RESULT_WINDOW="${M2_TOOL_RESULT_WINDOW:-8}" \
    GUI_OPERATOR_COMPRESS_EVERY="${M2_COMPRESS_EVERY:-8}" \
    GUI_OPERATOR_BUNDLE_ALLOWANCE="${M2_BUNDLE_ALLOWANCE:-6000}" \
    GUI_OPERATOR_BUNDLE_IMAGE_CAP="${M2_IMAGE_CAP:-2000}" \
    GUI_OPERATOR_BUNDLE_TOTAL_CAP="${M2_TOTAL_CAP:-3000}" \
    M2_SIM_ENABLED=1 \
    M2_DRIVER_ENABLED=1 \
    M2_DRIVER_DELAY_MS=2000 \
    M2_DRIVER_TIMEOUT_MS="${M2_DRIVER_TIMEOUT_MS:-45000}" \
    M2_TASK_FILE="$TASK_FILE" \
    M2_REPS="$REPS" \
    M2_LIMIT="$LIMIT" \
    M2_OUT="$OUT_DIR/trials.jsonl" \
    M2_SUMMARY="$OUT_DIR/trials-summary.json" \
    M2_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
    M2_TARGET_RESET="$OUT_DIR/target-reset" \
    M2_SIM_APPROVAL="${M2_SIM_APPROVAL:-allowed-once}" \
    dsh --profile "${M2_DSH_PROFILE:-graphic-dev}" "${PATCH_ARGS[@]}" --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$OUT_DIR/driver.log" 2>/dev/null || true
kill "$target_pid" 2>/dev/null || true
wait "$target_pid" 2>/dev/null || true
echo "label=$LABEL tasks=$(wc -l < "$TASK_FILE") reps=$REPS rc=$rc"
exit "$rc"
