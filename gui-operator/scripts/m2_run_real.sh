#!/usr/bin/env bash
# Real DeepSeek M2 path evidence: real provider + DSH session + Host safety +
# simulated human approval answerer. Used for the M2 approval and outbound
# context-policy evidence. The 20/120 task baseline is the separate simulated
# policy runner.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
LABEL="${1:-real-approval}"
PROMPT_FILE="${2:?prompt file}"
DISPLAY_ID="${M2_REAL_DISPLAY:-:99}"
OUT_DIR="${M2_OUT_DIR:-$ROOT/reports/M2/raw/$LABEL}"
PORT="${M2_PORT:-3096}"
mkdir -p "$OUT_DIR"
if [ "${M2_CLEAN_STATE:-0}" = "1" ]; then
  rm -rf "$OUT_DIR/blobs" "$OUT_DIR/ledger.sqlite3" "$OUT_DIR/ledger.sqlite3-wal" "$OUT_DIR/ledger.sqlite3-shm"     "$OUT_DIR/approvals.jsonl" "$OUT_DIR/host-audit.jsonl" "$OUT_DIR/control-requests.jsonl"     "$OUT_DIR/exposure.jsonl" "$OUT_DIR/environment-attachments.jsonl" "$OUT_DIR/emergency.token"     "$OUT_DIR/emergency.socket-path" "$OUT_DIR/emergency.sock" 2>/dev/null || true
fi
rm -f "$OUT_DIR/target-events.jsonl" "$OUT_DIR/target-ready" "$OUT_DIR/target-reset" "$OUT_DIR/driver.json"
if ! DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
  (DISPLAY=:1 Xephyr "$DISPLAY_ID" -screen 1280x800 -ac -nolisten tcp -noreset -br > "$OUT_DIR/xephyr.log" 2>&1 &)
  for _ in $(seq 1 60); do
    DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1 && break
    sleep 0.1
  done
fi
pkill -f "eval/tasks/m2-fixture/target_app.py --instance $LABEL" 2>/dev/null || true
DISPLAY="$DISPLAY_ID" GUI_TARGET_EVENTS="$OUT_DIR/target-events.jsonl" \
  GUI_TARGET_READY="$OUT_DIR/target-ready" GUI_TARGET_RESET="$OUT_DIR/target-reset" \
  python3 "$ROOT/eval/tasks/m2-fixture/target_app.py" --instance "$LABEL" > "$OUT_DIR/target-app.log" 2>&1 &
target_pid=$!
for _ in $(seq 1 60); do [ -f "$OUT_DIR/target-ready" ] && break; sleep 0.1; done
(
  cd "$ROOT"
  env DISPLAY="$DISPLAY_ID" GUI_OPERATOR_DISPLAY="$DISPLAY_ID" \
    GUI_OPERATOR_WIDTH=1280 GUI_OPERATOR_HEIGHT=800 \
    GUI_OPERATOR_SIDECAR_PYTHON="$PY" GUI_OPERATOR_DATA_DIR="$OUT_DIR" \
    GUI_OPERATOR_PERCEPTION_PROFILE=p1_scaffolded GUI_OPERATOR_OCR_MAX_ITEMS=200 \
    GUI_OPERATOR_EXPOSURE_PROVIDER=deepseek-official \
    M2_SIM_ENABLED=1 M2_SIM_APPROVAL=allowed-once \
    M1_DRIVER_ENABLED=1 M1_PROMPT_FILE="$PROMPT_FILE" \
    M1_DRIVER_OUT="$OUT_DIR/driver.json" M1_DRIVER_DELAY_MS=2000 \
    M1_DRIVER_TIMEOUT_MS="${M1_DRIVER_TIMEOUT_MS:-240000}" \
    M1_PROVIDER=deepseek-official M1_MODEL=deepseek-flash \
    dsh --profile graphic-dev --port "$PORT" --no-open
) > "$OUT_DIR/driver.log" 2>&1
rc=$?
sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$OUT_DIR/driver.log" 2>/dev/null || true
kill "$target_pid" 2>/dev/null || true
wait "$target_pid" 2>/dev/null || true
echo "label=$LABEL rc=$rc"
exit "$rc"
