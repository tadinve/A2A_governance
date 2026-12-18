#!/usr/bin/env bash
# Model-level evaluation: the real Inventory Agent instructions and model
# against a stubbed world (evals/agent/stub_inventory_agent). Needs Vertex AI
# access in GOOGLE_CLOUD_PROJECT (source init.sh); makes a few model calls.
# No Zoho, broker or deployed agent is touched.
#
#   bash scripts/run_agent_eval.sh            # default model (MODEL or gemini-2.5-flash)
#   MODEL=gemini-3.6-flash bash scripts/run_agent_eval.sh   # compare a candidate model (Optimize)
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ADK="$HOME/venv/a2agov-cloud/bin/adk"
[[ -x "$ADK" ]] || { echo "Missing $ADK. Run: UV_PROJECT_ENVIRONMENT=\$HOME/venv/a2agov-cloud uv sync --project cloud" >&2; exit 1; }
: "${GOOGLE_CLOUD_PROJECT:?source init.sh first}"
export GOOGLE_GENAI_USE_VERTEXAI=True GOOGLE_CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
cd "$ROOT/evals/agent"
"$ADK" eval stub_inventory_agent inventory_agent.evalset.json \
  --config_file_path test_config.json --print_detailed_results
