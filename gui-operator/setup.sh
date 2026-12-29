#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PYTHON="${PYTHON:-python3}"
"$PYTHON" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r sidecar/requirements-m5-dev.txt
npm install
npm run build
echo "setup complete: $PWD/.venv and $PWD/dist"
