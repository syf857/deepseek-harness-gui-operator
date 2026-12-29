#!/usr/bin/env bash
# Run M2 simulated-policy trials with multiple isolated Xephyr/DSH workers.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TASK_FILE="${1:?task file}"
LABEL="${2:?label}"
REPS="${M2_REPS:-3}"
WORKERS="${M2_WORKERS:-8}"
OUT_BASE="${M2_OUT_BASE:-$ROOT/reports/M2/raw}"
CHUNK_DIR="$OUT_BASE/$LABEL/chunks"
mkdir -p "$CHUNK_DIR"
rm -rf "$CHUNK_DIR"/chunk-* 2>/dev/null || true
"$ROOT/../.venv/bin/python" "$ROOT/scripts/m2_split_tasks.py" --task-file "$TASK_FILE" --workers "$WORKERS" --out-dir "$CHUNK_DIR"
pids=()
for index in $(seq 0 $((WORKERS - 1))); do
  chunk="$CHUNK_DIR/chunk-$index.jsonl"
  if [ ! -s "$chunk" ]; then continue; fi
  display=":$((99 + index))"
  port=$((3090 + index))
  (
    M2_DISPLAY="$display" M2_PORT="$port" M2_OUT_DIR="$CHUNK_DIR/chunk-$index" \
      M2_REPS="$REPS" M2_LIMIT=0 M2_SIM_APPROVAL="${M2_SIM_APPROVAL:-allowed-once}" \
      bash "$ROOT/scripts/m2_run_sim.sh" "$chunk" "worker-$index"
  ) > "$CHUNK_DIR/chunk-$index.log" 2>&1 &
  pids+=("$!")
done
rc=0
for pid in "${pids[@]}"; do
  wait "$pid" || rc=1
done
"$ROOT/../.venv/bin/python" "$ROOT/scripts/m2_aggregate.py" --chunk-dir "$CHUNK_DIR" --out "$OUT_BASE/$LABEL/trials.jsonl" --summary "$OUT_BASE/$LABEL/trials-summary.json"
echo "label=$LABEL tasks=$(wc -l < "$TASK_FILE") reps=$REPS workers=$WORKERS rc=$rc"
exit "$rc"
