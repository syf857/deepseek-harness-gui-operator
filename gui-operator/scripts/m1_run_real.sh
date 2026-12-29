#!/usr/bin/env bash
# Real-DSH M1 evidence runs. Requires isolated Xephyr displays :99 (1280x800)
# and :98 (1920x1080), and the graphic-dev DSH profile with m1-driver.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="${GUI_OPERATOR_SIDECAR_PYTHON:-$ROOT/.venv/bin/python}"
[ -x "$PY" ] || PY="$ROOT/../.venv/bin/python"
LABELS=(
  "p1-main|:99|1280|800|p1_scaffolded|80|m1-main-target.txt|#10141a|M1 100 TARGETS MAIN"
  "grounding|:99|1280|800|p1_scaffolded|150|m1-grounding.txt|#11161c|M1 100 TARGETS GROUNDING"
  "p0-raw|:99|1280|800|p0_raw|150|m1-observe-only.txt|#12171d|M1 100 TARGETS P0RAW"
  "p0-scaffolded|:99|1280|800|p0_scaffolded|150|m1-observe-only.txt|#13181e|M1 100 TARGETS P0SCAFFOLD"
  "p0-large-click|:98|1920|1080|p0_raw|150|m1-downsample-target.txt|#172335|M1 100 TARGETS DOWNSAMPLE"
)

pkill -f 'eval/tasks/m1-targets/target_app.py' 2>/dev/null || true

for spec in "${LABELS[@]}"; do
  IFS='|' read -r label display width height profile ocr_max prompt bg title <<< "$spec"
  dir="$ROOT/reports/M1/raw/$label"
  rm -rf "$dir"
  mkdir -p "$dir"
  echo "=== $label ($profile ${width}x${height} on $display) ==="
  pkill -f 'eval/tasks/m1-targets/target_app.py' 2>/dev/null || true
  sleep 0.2
  DISPLAY="$display" GUI_TARGET_BG="$bg" GUI_TARGET_TITLE="$title" \
    GUI_TARGET_EVENTS="$dir/target-events.jsonl" GUI_TARGET_READY="$dir/target-ready" \
    python3 "$ROOT/eval/tasks/m1-targets/target_app.py" > "$dir/target-app.log" 2>&1 &
  target_pid=$!
  ready=0
  for _ in $(seq 1 50); do
    if [ -f "$dir/target-ready" ]; then ready=1; break; fi
    sleep 0.1
  done
  if [ "$ready" != 1 ]; then
    echo "target did not become ready" >&2
    kill "$target_pid" 2>/dev/null || true
    exit 1
  fi
  (
    cd "$ROOT"
    env GUI_OPERATOR_DISPLAY="$display" \
      GUI_OPERATOR_WIDTH="$width" GUI_OPERATOR_HEIGHT="$height" \
      GUI_OPERATOR_SIDECAR_PYTHON="$PY" \
      GUI_OPERATOR_DATA_DIR="$dir" \
      GUI_OPERATOR_PERCEPTION_PROFILE="$profile" \
      GUI_OPERATOR_OCR_MAX_ITEMS="$ocr_max" \
      M1_DRIVER_ENABLED=1 \
      M1_PROMPT_FILE="$ROOT/eval/prompts/$prompt" \
      M1_DRIVER_OUT="$dir/driver.json" \
      M1_DRIVER_DELAY_MS=2000 \
      M1_DRIVER_TIMEOUT_MS=300000 \
      M1_PROVIDER=deepseek-official \
      M1_MODEL=deepseek-flash \
      dsh --profile graphic-dev --port 3099 --no-open
  ) > "$dir/dsh-server.log" 2>&1
  rc=$?
  sed -i -E 's/\?token=[A-Za-z0-9_-]+/?token=<redacted>/g' "$dir/dsh-server.log" 2>/dev/null || true
  kill "$target_pid" 2>/dev/null || true
  wait "$target_pid" 2>/dev/null || true
  echo "exit=$rc"
  if [ "$rc" != 0 ]; then
    tail -20 "$dir/dsh-server.log" >&2 || true
    exit "$rc"
  fi
done
