#!/usr/bin/env bash
set -euo pipefail

project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_root"

python_command="${PYTHON:-python3}"
"$python_command" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/vendor_cesium.py

if [[ ! -f .env ]]; then
  cp .env.example .env
fi

printf '%s\n' 'Setup complete. Check TILES_ROOT in .env, then run ./scripts/run.sh.'
