#!/usr/bin/env bash
set -euo pipefail

DEMO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DEMO_ROOT"
PY="$HOME/venv/a2agov/bin/python"   # uv env outside the project; see init.sh

if [[ ! -x "$PY" ]]; then
  echo "Missing $PY. Run: bash scripts/setup.sh" >&2
  exit 1
fi

"$PY" scripts/init_demo.py --reset-evidence
export PYTHONPATH="$DEMO_ROOT/src"
# Spans go to evidence/*.spans.jsonl by default so the demo stays offline.
# Set TRACE_EXPORTER=gcp (with ADC and GOOGLE_CLOUD_PROJECT) to also send them
# to Cloud Trace and see the local delegation chain next to the deployed agents.
export TRACE_EXPORTER="${TRACE_EXPORTER:-file}"

services=(
  "auth_broker_app:8108:auth-broker"
  "registry_app:8100:registry"
  "idp_app:8101:identity"
  "gateway_app:8102:gateway"
  "agent_a_app:8103:inventory-agent"
  "agent_b_app:8104:procurement-agent"
  "inventory_mcp_app:8105:inventory-mcp"
  "procurement_mcp_app:8106:procurement-mcp"
  "zoho_app:8107:zoho"
)

for spec in "${services[@]}"; do
  IFS=: read -r module port name <<<"$spec"
  if [[ -f "runtime/$name.pid" ]] && kill -0 "$(<"runtime/$name.pid")" 2>/dev/null; then
    echo "$name is already running"
    continue
  fi
  "$PY" -m uvicorn "governance_demo.$module:app" \
    --host 127.0.0.1 --port "$port" >"runtime/$name.log" 2>&1 &
  echo $! >"runtime/$name.pid"
done

for port in 8108 8100 8101 8102 8103 8104 8105 8106 8107; do
  ready=false
  for _ in {1..40}; do
    if curl -fsS "http://127.0.0.1:$port/health" >/dev/null; then
      ready=true
      break
    fi
    sleep 0.25
  done
  if [[ "$ready" != true ]]; then
    echo "Service on port $port failed to start. Check runtime/*.log" >&2
    bash scripts/stop_local.sh
    exit 1
  fi
done

echo "All eight services are ready. Run: bash scripts/run_demo.sh"
