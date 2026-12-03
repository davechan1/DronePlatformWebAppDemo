#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

python_command="${PYTHON:-python3}"
if [[ -z "${PYTHON:-}" && -x .venv/bin/python ]]; then
  python_command=".venv/bin/python"
fi

if [[ ! -f frontend/vendor/cesium/Cesium.js ]]; then
  printf '%s\n' 'Cesium assets are missing. Run ./scripts/setup.sh (or python3 scripts/vendor_cesium.py).' >&2
  exit 1
fi

arguments=(backend.app:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}")
if [[ -f .env ]]; then
  arguments+=(--env-file .env)
fi

exec "$python_command" -m uvicorn "${arguments[@]}" "$@"
