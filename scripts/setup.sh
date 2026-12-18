#!/usr/bin/env bash
set -euo pipefail

DEMO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DEMO_ROOT"

# The environment lives under ~/venv, never as .venv inside the project.
export UV_PROJECT_ENVIRONMENT="$HOME/venv/a2agov"
uv sync
"$UV_PROJECT_ENVIRONMENT/bin/python" scripts/init_demo.py

echo "Setup complete. In each terminal: source init.sh"
echo "Start with: bash scripts/start_local.sh"
