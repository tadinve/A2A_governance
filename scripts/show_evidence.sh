#!/usr/bin/env bash
set -euo pipefail
DEMO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DEMO_ROOT"
PY="$HOME/venv/a2agov/bin/python"   # uv env outside the project; see init.sh
"$PY" scripts/show_evidence.py
