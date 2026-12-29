#!/usr/bin/env bash
# M5 fork/replay check: real DSH session with M5 video observation, then a
# seeded fork. Verifies the Host closes the source episode, and the child seed
# carries the M5 tool result and its frame images without an active episode.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
LABEL="${1:-fork}"
DISPLAY_ID="${M5_FORK_DISPLAY:-:106}"
OUT_DIR="${M5_OUT_DIR:-$ROOT/reports/M5/fork/$LABEL}"
PORT="${M5_FORK_PORT:-3106}"
FIX="$ROOT/eval/tasks/m5-fixture"
mkdir -p "$OUT_DIR"
if [ "${M5_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR/blobs" "$OUT_DIR/ledger.sqlite3" "$OUT_DIR/ledger.sqlite3-wal" "$OUT_DIR/ledger.sqlite3-shm" \
    "$OUT_DIR/approvals.jsonl" "$OUT_DIR/host-audit.jsonl" "$OUT_DIR/control-requests.jsonl" \
    "$OUT_DIR/exposure.jsonl" "$OUT_DIR/environment-attachments.jsonl" "$OUT_DIR/emergency.token" \
    "$OUT_DIR/emergency.socket-path" "$OUT_DIR/emergency.sock" 2>/dev/null || true
fi
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" "$OUT_DIR/fork.json" "$OUT_DIR/driver.log"
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen 640x480 -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do
    if DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then break; fi
    sleep 0.1
  done
fi
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  echo "M5 fork isolated display $DISPLAY_ID did not start" >&2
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
  echo "M5 fork target did not become ready" >&2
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
    GUI_OPERATOR_PERCEPTION_PROFILE=p0_raw \
    GUI_OPERATOR_EXPOSURE_PROVIDER=deepseek-official \
    GUI_OPERATOR_BUNDLE_ALLOWANCE=16000 \
    GUI_OPERATOR_BUNDLE_IMAGE_CAP=8000 \
    GUI_OPERATOR_BUNDLE_TOTAL_CAP=12000 \
    GUI_OPERATOR_VIDEO_ENABLED=1 \
    GUI_OPERATOR_VIDEO_MAX_FRAMES=4 \
    GUI_OPERATOR_VIDEO_INTERVAL_MS=5 \
    GUI_OPERATOR_AUDIO_ENABLED=0 \
    M0_DRIVER_ENABLED=1 \
    M0_FORK_TEST=1 \
    M0_FORK_M5=1 \
    M0_FORK_PROMPT='Call gui_observe with include_screen=false and include_video=true, video_frames=2. Then reply with only the word observed. Do not call gui_act, note, wait, or finish.' \
    M0_DRIVER_DELAY_MS=2000 \
    M0_DRIVER_TIMEOUT_MS="${M5_FORK_TIMEOUT_MS:-90000}" \
    M0_PROVIDER=deepseek-official M0_MODEL=deepseek-flash \
    M0_DRIVER_OUT="$OUT_DIR/fork.json" \
    dsh --profile "${M5_DSH_PROFILE:-graphic-dev}" --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$OUT_DIR/driver.log" 2>/dev/null || true
kill "$target_pid" 2>/dev/null || true
wait "$target_pid" 2>/dev/null || true
echo "label=$LABEL rc=$rc"
exit "$rc"
