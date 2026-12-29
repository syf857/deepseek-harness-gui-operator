#!/usr/bin/env bash
# Run the frozen 120-task command-profile real-VLM batch with multiple isolated
# targets. Labels are m4cmd-worker-* so they never match the graphic worker labels.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TASK_FILE="${1:?task file}"
LABEL="${2:?label}"
REPS="${M4_REPS:-3}"
WORKERS="${M4_WORKERS:-3}"
OUT_BASE="${M4_OUT_BASE:-$ROOT/reports/M4/raw/command-real-frozen120}"
CHUNK_DIR="$OUT_BASE/$LABEL/chunks"
mkdir -p "$CHUNK_DIR"
rm -rf "$CHUNK_DIR"/chunk-* 2>/dev/null || true
"$ROOT/../.venv/bin/python" "$ROOT/scripts/m2_split_tasks.py" --task-file "$TASK_FILE" --workers "$WORKERS" --out-dir "$CHUNK_DIR"
pids=()
for index in $(seq 0 $((WORKERS - 1))); do
  chunk="$CHUNK_DIR/chunk-$index.jsonl"
  if [ ! -s "$chunk" ]; then continue; fi
  display=":$((107 + index))"
  port=$((3107 + index))
  (
    M4_DISPLAY="$display" M4_PORT="$port" M4_OUT_DIR="$CHUNK_DIR/chunk-$index" \
      M4_CLEAN_STATE=1 M4_REPS="$REPS" M4_LIMIT=0 \
      M4_TASK_PROVIDER=deepseek-official M4_TASK_MODEL=deepseek-flash M4_TASK_REAL=1 \
      M4_DRIVER_TIMEOUT_MS=90000 M4_MAX_MODEL_STEPS="${M4_MAX_MODEL_STEPS:-14}" \
      bash "$ROOT/scripts/m4_run_command.sh" "m4cmd-worker-$index" "$chunk"
  ) > "$CHUNK_DIR/chunk-$index.log" 2>&1 &
  pids+=("$!")
done
rc=0
for pid in "${pids[@]}"; do
  wait "$pid" || rc=1
done
"$ROOT/../.venv/bin/python" "$ROOT/scripts/m4_aggregate_command.py" --chunk-dir "$CHUNK_DIR" --out "$OUT_BASE/$LABEL/trials.jsonl" --summary "$OUT_BASE/$LABEL/trials-summary.json"
echo "label=$LABEL tasks=$(wc -l < "$TASK_FILE") reps=$REPS workers=$WORKERS rc=$rc"
exit "$rc"
