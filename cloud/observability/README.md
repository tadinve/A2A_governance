# Observe in the cloud

Logs say what happened. Traces say how long each step took and in what order.
Metrics show the trend. This folder wires all three for the deployed system.

| Signal | Where it goes | Fed by |
|---|---|---|
| Logs | Cloud Logging, then BigQuery (`a2a_audit`) for trends | `governance_demo/audit.py`: one JSON line per audit event on stdout, with `logging.googleapis.com/trace` so each line links to its trace |
| Traces | Cloud Trace | OpenTelemetry in every service (`TRACE_EXPORTER=gcp`) and ADK agents (`--otel_to_cloud`) |
| Metrics | Cloud Monitoring | Log-based metrics in `metrics/` (counts from audit events) plus Cloud Run's built-in request count and latency |

| File | Purpose |
|---|---|
| `metrics/*.json` | Log-based metric definitions |
| `alerts/*.json` | Alert policies, each with owner and runbook text |
| `dashboard.json` | One operations dashboard, tiles numbered by metric (M1–M8) |
| `queries/*.sql` | BigQuery trend queries over the audit sink |
| `setup_observability.sh` | Creates all of the above. Plan-only unless `--apply` |

The same metric definitions run locally, offline, against `evidence/`:
`uv run python scripts/metrics_report.py`.

**Known gap:** the agents on Agent Engine emit traces but no audit events. The
audit-based metrics therefore cover the two Cloud Run services (purchasing UI,
Auth Broker), and agent behaviour is observed through Cloud Trace.
