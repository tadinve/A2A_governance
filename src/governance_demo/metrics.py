"""The nine operating metrics, computed from the two evidence streams.

Logs say what happened, traces say how long each step took, metrics show the
trend. Locally the metrics are derived offline from the same records the
deployment sends to Cloud Logging (audit events) and Cloud Trace (spans); in
the cloud the counters become log-based metrics and latency comes from traces
(see cloud/observability/). One definition, two places to compute it, so the
local numbers and the dashboard mean the same thing.

Every metric reports where its number comes from, and a metric that cannot be
computed from the available evidence says so instead of reporting zero.
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

# Routes that are infrastructure, not work: excluded from request and latency
# figures so a health checker does not flatter the numbers.
NON_WORK_ROUTES = {"/health", "/healthz", "/jwks"}

# Audit events naming the specific control that refused something (metric 7).
# Every refused request is also recorded once as REQUEST_DENIED, which is what
# the total counts, so a control that also logs its own event is not counted twice.
DENIAL_EVENTS = {
    "AUTHORIZATION_DENIED", "AUTHENTICATION_DENIED", "CONTENT_BLOCKED",
    "SEPARATION_OF_DUTIES_DENIED", "DELEGATION_SUBJECT_TOKEN_REJECTED",
    "BROKER_CALLER_REJECTED", "BROKER_TOKEN_VERIFY_FAILED",
    "DELEGATION_EXCHANGE_DENIED", "DELEGATION_MINT_DENIED", "TOKEN_EXCHANGE_DENIED",
}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a torn last line must not hide every other record
    return rows


def load_evidence(evidence_dir: Path) -> tuple[list[dict], list[dict]]:
    audit = load_jsonl(evidence_dir / "audit.jsonl")
    spans: list[dict] = []
    for path in sorted(evidence_dir.glob("*.spans.jsonl")):
        spans.extend(load_jsonl(path))
    return audit, spans


def percentile(values: list[float], q: float) -> float | None:
    """Nearest-rank percentile; None for no data (never 0)."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), round(q / 100 * len(ordered) + 0.5)))
    return ordered[rank - 1]


def _server_spans(spans: Iterable[dict]) -> list[dict]:
    return [s for s in spans
            if "http.route" in s.get("attributes", {})
            and s["attributes"]["http.route"] not in NON_WORK_ROUTES]


def _ms(span: dict) -> float:
    return (span["end_ns"] - span["start_ns"]) / 1e6


def _ts(event: dict) -> float:
    return datetime.fromisoformat(event["timestamp"]).timestamp()


def compute(audit: list[dict], spans: list[dict],
            eval_results: dict | None = None) -> dict[str, Any]:
    server = _server_spans(spans)
    events = Counter(e.get("event") for e in audit)
    by_service: dict[str, list[dict]] = defaultdict(list)
    for s in server:
        by_service[s.get("service") or "unknown"].append(s)

    window_s = None
    if server:
        window_s = (max(s["end_ns"] for s in server) - min(s["start_ns"] for s in server)) / 1e9

    # 1. Requests per minute, per service.
    m1 = {svc: {"requests": len(rows),
                "per_minute": round(len(rows) / (window_s / 60), 2) if window_s else None}
          for svc, rows in sorted(by_service.items())}

    # 2. Error rate by type: HTTP status class on server spans.
    m2 = {}
    for svc, rows in sorted(by_service.items()):
        codes = Counter(int(s["attributes"].get("http.status_code", 0)) for s in rows)
        errors = {str(code): n for code, n in sorted(codes.items()) if code >= 400}
        m2[svc] = {"error_rate": round(sum(errors.values()) / len(rows), 3), "by_status": errors}

    # 3. Latency per service (server spans) and end to end (whole trace).
    m3 = {svc: {"p50_ms": _round(percentile([_ms(s) for s in rows], 50)),
                "p95_ms": _round(percentile([_ms(s) for s in rows], 95)),
                "n": len(rows)}
          for svc, rows in sorted(by_service.items())}
    traces: dict[str, list[dict]] = defaultdict(list)
    for s in server:
        traces[s["trace_id"]].append(s)
    e2e = [(max(x["end_ns"] for x in t) - min(x["start_ns"] for x in t)) / 1e6
           for t in traces.values() if len(t) > 1]   # multi-hop traces only
    m3["_end_to_end"] = {"p50_ms": _round(percentile(e2e, 50)),
                         "p95_ms": _round(percentile(e2e, 95)), "n": len(e2e)}

    # 4. Tokens per completed order: from GenAI semantic-convention attributes
    # that ADK emits on model spans. The local demo has no model.
    tokens = sum(int(s.get("attributes", {}).get(k, 0))
                 for s in spans for k in ("gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"))
    approved = events.get("PURCHASE_ORDER_APPROVED", 0) + events.get("APPROVED", 0)
    m4 = ({"tokens": tokens, "orders": approved,
           "tokens_per_order": round(tokens / approved, 1) if approved else None}
          if tokens else {"status": "not available", "reason": "no model spans in this evidence "
                          "(the local demo has no LLM; cloud ADK agents emit gen_ai.usage.*)"})

    # 5. Workflow completion: requests that ended in an approved order. Whether
    # the order was *correct* is an evaluation question (metric 9).
    requests = events.get("USER_REQUEST_ACCEPTED", 0) + events.get("CHECK_STARTED", 0)
    m5 = {"requests": requests, "approved_orders": approved,
          "completion_rate": round(approved / requests, 3) if requests else None}

    # 6. Approval rate and time to approval, per purchase order.
    submitted = {e["po_id"]: _ts(e) for e in audit
                 if e.get("event") == "PURCHASE_ORDER_SUBMITTED" and e.get("po_id")}
    decided = {e["po_id"]: _ts(e) for e in audit
               if e.get("event") == "PURCHASE_ORDER_APPROVED" and e.get("po_id")}
    waits = [decided[p] - submitted[p] for p in decided if p in submitted]
    m6 = {"submitted": len(submitted), "approved": len(decided),
          "approval_rate": round(len(decided) / len(submitted), 3) if submitted else None,
          "time_to_approval_p50_s": _round(percentile(waits, 50)),
          "time_to_approval_p95_s": _round(percentile(waits, 95))}

    # 7. Policy denials: every refused request once, then which control refused.
    refused = [e for e in audit if e.get("event") == "REQUEST_DENIED"]
    m7 = {"refused_requests": len(refused),
          "by_component": dict(sorted(Counter(e.get("component") for e in refused).items())),
          "by_control": {ev: n for ev, n in sorted(events.items()) if ev in DENIAL_EVENTS}}

    # 8. Duplicate orders prevented: retries answered from the idempotency record.
    m8 = {"idempotent_replays": events.get("IDEMPOTENT_REPLAY", 0),
          "orders_created": events.get("PURCHASE_ORDER_CREATED", 0)}

    # 9. Golden-dataset score, written by the evaluation run (Chapter 2).
    m9 = (eval_results if eval_results is not None
          else {"status": "not measured", "reason": "no evidence/eval_results.json; run the evaluation"})

    return {
        "window_seconds": _round(window_s),
        "evidence": {"audit_events": len(audit), "spans": len(spans), "server_spans": len(server)},
        "m1_requests": m1, "m2_errors": m2, "m3_latency": m3, "m4_tokens": m4,
        "m5_completion": m5, "m6_approval": m6, "m7_denials": m7, "m8_duplicates": m8,
        "m9_quality": m9,
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)
