#!/usr/bin/env bash
set -euo pipefail

if ! command -v python >/dev/null 2>&1; then
  printf '%s\n' "python not found in PATH" >&2
  exit 127
fi

python -m ruff check .
python -m pytest -q
