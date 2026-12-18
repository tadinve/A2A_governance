"""Compute the nine operating metrics from local evidence and print a report.

    uv run python scripts/metrics_report.py            # table
    uv run python scripts/metrics_report.py --json     # raw JSON

Writes evidence/metrics.json either way. Reads evidence/audit.jsonl,
evidence/*.spans.jsonl and, if present, evidence/eval_results.json.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from governance_demo.metrics import compute, load_evidence  # noqa: E402

EVIDENCE = ROOT / "evidence"


def main() -> int:
    audit, spans = load_evidence(EVIDENCE)
    eval_path = EVIDENCE / "eval_results.json"
    eval_results = json.loads(eval_path.read_text()) if eval_path.exists() else None
    report = compute(audit, spans, eval_results)
    (EVIDENCE / "metrics.json").write_text(json.dumps(report, indent=2, sort_keys=True))

    if "--json" in sys.argv:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    ev = report["evidence"]
    print(f"Evidence: {ev['audit_events']} audit events, {ev['spans']} spans "
          f"({ev['server_spans']} server), window {report['window_seconds']} s\n")
    print("1. Requests per service")
    for svc, m in report["m1_requests"].items():
        print(f"   {svc:28} {m['requests']:5} requests  {m['per_minute']} /min")
    print("2. Errors (HTTP >= 400) per service")
    for svc, m in report["m2_errors"].items():
        if m["by_status"]:
            print(f"   {svc:28} rate {m['error_rate']:.3f}  {m['by_status']}")
    print("3. Latency (ms)")
    for svc, m in report["m3_latency"].items():
        print(f"   {svc:28} p50 {m['p50_ms']}  p95 {m['p95_ms']}  (n={m['n']})")
    for key, title in (("m4_tokens", "4. Tokens per order"), ("m5_completion", "5. Workflow completion"),
                       ("m6_approval", "6. Approval"), ("m7_denials", "7. Policy denials"),
                       ("m8_duplicates", "8. Duplicates prevented"), ("m9_quality", "9. Golden-dataset quality")):
        print(f"{title}\n   {json.dumps(report[key], sort_keys=True)}")
    print(f"\nWrote {EVIDENCE / 'metrics.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
