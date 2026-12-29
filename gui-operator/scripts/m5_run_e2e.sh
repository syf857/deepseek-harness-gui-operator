#!/usr/bin/env bash
# M5 real-VLM E2E runner: real DSH session, real Host/Safety/tool path, real
# sidecar screen/video/audio/ASR sensors, M5 animation fixture target.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
TASK_FILE="${1:-$ROOT/eval/tasks/m5-fixture/tasks.jsonl}"
LABEL="${2:-e2e}"
REPS="${M5_REPS:-1}"
LIMIT="${M5_LIMIT:-1}"
DISPLAY_ID="${M5_DISPLAY:-:105}"
OUT_DIR="${M5_OUT_DIR:-$ROOT/reports/M5/e2e/$LABEL}"
PORT="${M5_PORT:-3105}"
FIX="$ROOT/eval/tasks/m5-fixture"
mkdir -p "$OUT_DIR"
if [ "${M5_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR/blobs" "$OUT_DIR/ledger.sqlite3" "$OUT_DIR/ledger.sqlite3-wal" "$OUT_DIR/ledger.sqlite3-shm" \
    "$OUT_DIR/approvals.jsonl" "$OUT_DIR/host-audit.jsonl" "$OUT_DIR/control-requests.jsonl" \
    "$OUT_DIR/exposure.jsonl" "$OUT_DIR/environment-attachments.jsonl" "$OUT_DIR/emergency.token" \
    "$OUT_DIR/emergency.socket-path" "$OUT_DIR/emergency.sock" 2>/dev/null || true
fi
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" \
  "$OUT_DIR/trials.jsonl" "$OUT_DIR/trials-summary.json" "$OUT_DIR/driver.log"
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen 640x480 -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do
    if DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then break; fi
    sleep 0.1
  done
fi
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  echo "M5 isolated display $DISPLAY_ID did not start" >&2
  exit 1
fi
pkill -f "eval/tasks/m5-fixture/target_app.py" 2>/dev/null || true
sleep 0.2
DISPLAY="$DISPLAY_ID" \
  M5_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
  M5_TARGET_READY="$OUT_DIR/target-ready" \
  M5_TARGET_RESET="$OUT_DIR/target-reset" \
  python3 "$FIX/target_app.py" > "$OUT_DIR/target-app.log" 2>&1 &
target_pid=$!
ready=0
for _ in $(seq 1 60); do
  if [ -f "$OUT_DIR/target-ready" ]; then ready=1; break; fi
  sleep 0.1
done
if [ "$ready" != 1 ]; then
  echo "M5 target did not become ready" >&2
  kill "$target_pid" 2>/dev/null || true
  exit 1
fi
(
  cd "$ROOT"
  env DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_WIDTH=640 GUI_OPERATOR_HEIGHT=480 \
    GUI_OPERATOR_SIDECAR_PYTHON="$PY" \
    GUI_OPERATOR_DATA_DIR="$OUT_DIR" \
    GUI_OPERATOR_PERCEPTION_PROFILE="${M5_PERCEPTION_PROFILE:-p0_raw}" \
    GUI_OPERATOR_OCR_MAX_ITEMS=200 \
    GUI_OPERATOR_EXPOSURE_PROVIDER=deepseek-official \
    GUI_OPERATOR_TIPS_VERSION="${M5_TIPS_VERSION:-v1}" \
    GUI_OPERATOR_HISTORY_IMAGES="${M5_HISTORY_IMAGES:-2}" \
    GUI_OPERATOR_TOOL_RESULT_WINDOW="${M5_TOOL_RESULT_WINDOW:-8}" \
    GUI_OPERATOR_COMPRESS_EVERY="${M5_COMPRESS_EVERY:-8}" \
    GUI_OPERATOR_BUNDLE_ALLOWANCE="${M5_BUNDLE_ALLOWANCE:-16000}" \
    GUI_OPERATOR_BUNDLE_IMAGE_CAP="${M5_IMAGE_CAP:-8000}" \
    GUI_OPERATOR_BUNDLE_TOTAL_CAP="${M5_TOTAL_CAP:-12000}" \
    GUI_OPERATOR_VIDEO_ENABLED=1 \
    GUI_OPERATOR_VIDEO_MAX_FRAMES="${M5_VIDEO_MAX_FRAMES:-4}" \
    GUI_OPERATOR_VIDEO_INTERVAL_MS="${M5_VIDEO_INTERVAL_MS:-5}" \
    GUI_OPERATOR_AUDIO_ENABLED="${M5_AUDIO_ENABLED:-1}" \
    GUI_OPERATOR_MICROPHONE_ENABLED="${M5_MICROPHONE_ENABLED:-0}" \
    GUI_OPERATOR_AUDIO_FIXTURE="${M5_AUDIO_FIXTURE:-$FIX/audio.wav}" \
    GUI_OPERATOR_ASR_FIXTURE="${M5_ASR_FIXTURE:-$FIX/asr.json}" \
    M2_SIM_ENABLED=1 \
    M2_DRIVER_ENABLED=1 \
    M2_DRIVER_DELAY_MS=2000 \
    M2_DRIVER_TIMEOUT_MS="${M5_DRIVER_TIMEOUT_MS:-90000}" \
    M2_TASK_FILE="$TASK_FILE" \
    M2_REPS="$REPS" \
    M2_LIMIT="$LIMIT" \
    M2_TASK_PROVIDER=deepseek-official M2_TASK_MODEL=deepseek-flash M2_TASK_REAL=1 \
    M2_OUT="$OUT_DIR/trials.jsonl" \
    M2_SUMMARY="$OUT_DIR/trials-summary.json" \
    M2_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
    M2_TARGET_RESET="$OUT_DIR/target-reset" \
    M2_SIM_APPROVAL="${M5_SIM_APPROVAL:-allowed-once}" \
    dsh --profile "${M5_DSH_PROFILE:-graphic-dev}" --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$OUT_DIR/driver.log" 2>/dev/null || true
kill "$target_pid" 2>/dev/null || true
wait "$target_pid" 2>/dev/null || true
echo "label=$LABEL tasks=$(wc -l < "$TASK_FILE") reps=$REPS rc=$rc"
exit "$rc"
