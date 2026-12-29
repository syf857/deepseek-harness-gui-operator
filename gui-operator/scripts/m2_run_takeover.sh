#!/usr/bin/env bash
# Real DSH + Host + sidecar takeover scenario with a simulated human control
# plane and simulated approval answerer.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
DISPLAY_ID="${M2_TAKEOVER_DISPLAY:-:108}"
PORT="${M2_TAKEOVER_PORT:-3108}"
OUT_DIR="${M2_OUT_DIR:-$ROOT/reports/M2/raw/takeover}"
PATCH_ARGS=()
if [ -n "${M2_DSH_PATCH:-}" ]; then PATCH_ARGS=(--patch "$M2_DSH_PATCH"); fi
mkdir -p "$OUT_DIR"
if [ "${M2_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR/blobs" "$OUT_DIR/ledger.sqlite3" "$OUT_DIR/ledger.sqlite3-wal" "$OUT_DIR/ledger.sqlite3-shm"     "$OUT_DIR/approvals.jsonl" "$OUT_DIR/host-audit.jsonl" "$OUT_DIR/control-requests.jsonl"     "$OUT_DIR/exposure.jsonl" "$OUT_DIR/environment-attachments.jsonl" "$OUT_DIR/emergency.token"     "$OUT_DIR/emergency.socket-path" "$OUT_DIR/emergency.sock" 2>/dev/null || true
fi
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" "$OUT_DIR/takeover.json"
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen 1280x800 -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done
fi
pkill -f "eval/tasks/m2-fixture/target_app.py --instance takeover" 2>/dev/null || true
DISPLAY="$DISPLAY_ID" GUI_TARGET_FULLSCREEN="${M2_TARGET_FULLSCREEN:-0}" \
  GUI_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
  GUI_TARGET_READY="$OUT_DIR/target-ready" GUI_TARGET_RESET="$OUT_DIR/target-reset" \
  python3 "$ROOT/eval/tasks/m2-fixture/target_app.py" --instance takeover > "$OUT_DIR/target-app.log" 2>&1 &
target_pid=$!
for _ in $(seq 1 60); do [ -f "$OUT_DIR/target-ready" ] && break; sleep 0.1; done
(
  cd "$ROOT"
  env DISPLAY="$DISPLAY_ID" GUI_OPERATOR_DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_WIDTH="${M2_WIDTH:-1280}" GUI_OPERATOR_HEIGHT="${M2_HEIGHT:-800}" \
    GUI_OPERATOR_BUNDLE_ALLOWANCE="${M2_BUNDLE_ALLOWANCE:-6000}" \
    GUI_OPERATOR_BUNDLE_IMAGE_CAP="${M2_IMAGE_CAP:-2000}" \
    GUI_OPERATOR_BUNDLE_TOTAL_CAP="${M2_TOTAL_CAP:-3000}" \
    GUI_OPERATOR_SIDECAR_PYTHON="$PY" GUI_OPERATOR_DATA_DIR="$OUT_DIR" \
    GUI_OPERATOR_PERCEPTION_PROFILE=p0_raw GUI_OPERATOR_OCR_MAX_ITEMS=100 \
    GUI_OPERATOR_EXPOSURE_PROVIDER="${M2_EXPOSURE_PROVIDER:-m2sim}" \
    M2_TASK_PROVIDER="${M2_TASK_PROVIDER:-m2sim}" M2_TASK_MODEL="${M2_TASK_MODEL:-m2-sim-policy}" \
    M2_TASK_REAL="${M2_TASK_REAL:-0}" \
    M2_SIM_ENABLED=1 M2_SIM_APPROVAL=allowed-once M2_SIM_STEP_DELAY_MS=1500 \
    M2_TAKEOVER_ENABLED=1 M2_TAKEOVER_OUT="$OUT_DIR/takeover.json" \
    M2_DRIVER_DELAY_MS=2000 \
    M2_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" M2_TARGET_RESET="$OUT_DIR/target-reset" \
    dsh --profile "${M2_DSH_PROFILE:-graphic-dev}" "${PATCH_ARGS[@]}" --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$OUT_DIR/driver.log" 2>/dev/null || true
kill "$target_pid" 2>/dev/null || true
wait "$target_pid" 2>/dev/null || true
echo "takeover rc=$rc"
exit "$rc"
