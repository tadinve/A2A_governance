#!/usr/bin/env bash
set -euo pipefail
DEMO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DEMO_ROOT"
PY="$HOME/venv/a2agov/bin/python"   # uv env outside the project; see init.sh
export PYTHONPATH="$DEMO_ROOT/src"

"$PY" scripts/init_demo.py
"$PY" -m pytest -q
bash scripts/start_local.sh
trap 'bash scripts/stop_local.sh' EXIT
bash scripts/run_demo.sh
"$PY" scripts/show_evidence.py >/dev/null
grep -q '"event": "ITEMS_READ"' evidence/audit.jsonl
grep -q '"event": "PURCHASE_ORDER_APPROVED"' evidence/audit.jsonl
grep -q '"event": "MCP_TOOL_CALLED"' evidence/audit.jsonl
# Every refusal in demo step [7] must leave an audit record, and the metrics
# must count it: a refusal nobody can count is a refusal nobody can alert on.
grep -q '"event": "REQUEST_DENIED"' evidence/audit.jsonl
"$PY" scripts/metrics_report.py >/dev/null
"$PY" - <<'PYCHECK'
import json
m = json.load(open("evidence/metrics.json"))
assert m["m7_denials"]["refused_requests"] >= 3, m["m7_denials"]
assert m["m6_approval"]["approved"] >= 1, m["m6_approval"]
assert all("trace_id" in e for e in map(json.loads, open("evidence/audit.jsonl")) if e["event"] == "PURCHASE_ORDER_APPROVED")
PYCHECK
echo "Verification passed."
