"""Observe: logs join traces, refusals are always recorded, metrics never invent zeros.

Covers GOV-10 (audit without credentials), GOV-17 (audit records carry the trace
id) and the metric definitions in governance_demo.metrics.
"""
from __future__ import annotations

import json
import os
import tempfile

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider

os.environ.setdefault("INVENTORY_UI_DB", os.path.join(tempfile.mkdtemp(), "t.sqlite3"))

from governance_demo import audit, metrics  # noqa: E402
from governance_demo.telemetry import audit_refusals  # noqa: E402

TRACER = TracerProvider().get_tracer("test")   # local provider: never touches the global one


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "EVIDENCE_DIR", tmp_path)
    return tmp_path


def audit_lines(evidence) -> list[dict]:
    return [json.loads(line) for line in (evidence / "audit.jsonl").read_text().splitlines()]


def stdout_lines(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


# --- audit records and traces (GOV-17) -------------------------------------

def test_an_audit_record_carries_the_trace_of_the_request_that_caused_it(evidence, capsys, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "demo-project")
    with TRACER.start_as_current_span("approve") as span:
        audit.record("zoho-emulator", "PURCHASE_ORDER_APPROVED", po_id="PO-1")
        trace_id = f"{span.get_span_context().trace_id:032x}"
    assert audit_lines(evidence)[-1]["trace_id"] == trace_id
    line = stdout_lines(capsys)[-1]
    # Cloud Logging's special fields: this is what makes "View trace" work.
    assert line["logging.googleapis.com/trace"] == f"projects/demo-project/traces/{trace_id}"
    assert line["logging.googleapis.com/spanId"] == audit_lines(evidence)[-1]["span_id"]


def test_an_audit_record_outside_any_span_is_still_written(evidence):
    audit.record("test", "SOMETHING_HAPPENED")
    entry = audit_lines(evidence)[-1]
    assert entry["event"] == "SOMETHING_HAPPENED"
    assert "trace_id" not in entry


def test_no_audit_record_carries_a_credential(evidence, capsys):
    """GOV-10: redaction holds in both destinations."""
    audit.record("test", "TOKEN_USED", token="eyJ.secret", password="hunter2", client_secret="s3",
                 url="https://mcp.example/key=abc", user="demo-user")
    for entry in (audit_lines(evidence)[-1], stdout_lines(capsys)[-1]["audit"]):
        assert entry["token"] == entry["password"] == entry["client_secret"] == entry["url"] == "<redacted>"
        assert entry["user"] == "demo-user"


def test_refusals_are_logged_as_warnings_and_everything_else_as_info():
    assert audit.severity("REQUEST_DENIED") == "WARNING"
    assert audit.severity("CONTENT_BLOCKED") == "WARNING"
    assert audit.severity("BROKER_TOKEN_VERIFY_FAILED") == "WARNING"
    assert audit.severity("WRITES_PAUSED") == "WARNING"
    assert audit.severity("PURCHASE_ORDER_APPROVED") == "INFO"


def test_urls_in_free_text_are_scrubbed():
    assert audit.scrub_urls("POST https://x.run.app/mcp?key=abc failed") == "POST <url> failed"


# --- every refusal is recorded ---------------------------------------------

def refusing_app() -> TestClient:
    app = FastAPI()
    audit_refusals(app, "test-service")

    @app.get("/orders/{order_id}")
    def read(order_id: str) -> dict:
        if order_id == "forbidden":
            raise HTTPException(403, "not yours")
        if order_id == "anonymous":
            raise HTTPException(401, "sign in")
        if order_id == "missing":
            raise HTTPException(404, "no such order")
        return {"ok": True}

    return TestClient(app)


def test_every_401_and_403_leaves_a_request_denied_record(evidence):
    client = refusing_app()
    assert client.get("/orders/forbidden").status_code == 403
    assert client.get("/orders/anonymous").status_code == 401
    denied = [e for e in audit_lines(evidence) if e["event"] == "REQUEST_DENIED"]
    assert [e["status"] for e in denied] == [403, 401]
    # The route template, not the raw path: ids do not explode metric cardinality.
    assert {e["route"] for e in denied} == {"/orders/{order_id}"}
    assert denied[0]["component"] == "test-service"


def test_successes_and_not_found_are_not_counted_as_refusals(evidence):
    client = refusing_app()
    assert client.get("/orders/1").status_code == 200
    assert client.get("/orders/missing").status_code == 404
    path = evidence / "audit.jsonl"
    assert not path.exists() or not any(e["event"] == "REQUEST_DENIED" for e in audit_lines(evidence))


def test_a_refused_request_still_gets_its_original_error_body():
    response = refusing_app().get("/orders/forbidden")
    assert response.json() == {"detail": "not yours"}


# --- duplicates prevented and UI decisions reach the audit stream ----------

def test_a_retried_order_is_recorded_as_an_idempotent_replay(evidence):
    from test_approval_and_idempotency import draft
    from governance_demo import zoho_app

    zoho_app.PURCHASE_ORDERS.clear()
    zoho_app.IDEMPOTENCY.clear()
    client = TestClient(zoho_app.app)
    draft(client, idempotency_key="retry-me")
    draft(client, idempotency_key="retry-me")
    events = [e["event"] for e in audit_lines(evidence)]
    assert events.count("PURCHASE_ORDER_CREATED") == 1
    assert events.count("IDEMPOTENT_REPLAY") == 1


def test_ui_activity_is_also_an_audit_event(evidence):
    from inventory_ui import store

    run_id = store.create_run("requester@example.com", "org1", "SKU", "DRAFTING", "direct")
    store.log(run_id, "separation_of_duties_denied", "see https://secret.example/key")
    entry = audit_lines(evidence)[-1]
    assert entry["component"] == "inventory-ui"
    assert entry["event"] == "SEPARATION_OF_DUTIES_DENIED"
    assert entry["run_id"] == run_id
    assert "secret.example" not in entry["detail"]


# --- metric definitions -----------------------------------------------------

def span(service, route, start_ms, dur_ms, status=200, trace="t1"):
    return {"service": service, "trace_id": trace, "start_ns": int(start_ms * 1e6),
            "end_ns": int((start_ms + dur_ms) * 1e6), "name": f"GET {route}",
            "attributes": {"http.route": route, "http.status_code": status}}


def event(name, ts="2026-12-17T10:00:00+00:00", **kw):
    return {"event": name, "timestamp": ts, **kw}


def test_no_evidence_means_no_numbers_not_zeros():
    report = metrics.compute([], [])
    assert report["m3_latency"]["_end_to_end"]["p50_ms"] is None
    assert report["m5_completion"]["completion_rate"] is None
    assert report["m6_approval"]["approval_rate"] is None
    assert report["m4_tokens"]["status"] == "not available"
    assert report["m9_quality"]["status"] == "not measured"


def test_health_checks_do_not_count_as_work():
    report = metrics.compute([], [span("a", "/health", 0, 1), span("a", "/orders", 0, 10)])
    assert report["m1_requests"]["a"]["requests"] == 1


def test_latency_percentiles_and_error_rate():
    spans = [span("a", "/x", i * 10, d, status=s, trace=f"t{i}")
             for i, (d, s) in enumerate([(10, 200), (20, 200), (30, 403), (100, 200)])]
    report = metrics.compute([], spans)
    assert report["m3_latency"]["a"]["p50_ms"] == 20
    assert report["m3_latency"]["a"]["p95_ms"] == 100
    assert report["m2_errors"]["a"] == {"error_rate": 0.25, "by_status": {"403": 1}}


def test_end_to_end_latency_spans_the_whole_trace():
    spans = [span("ui", "/check", 0, 500, trace="t"), span("agent", "/a2a", 100, 300, trace="t")]
    assert metrics.compute([], spans)["m3_latency"]["_end_to_end"]["p50_ms"] == 500


def test_each_refused_request_is_counted_once_and_attributed_to_its_control():
    audit_rows = [event("REQUEST_DENIED", component="agent-gateway"),
                  event("AUTHORIZATION_DENIED", component="agent-gateway"),
                  event("REQUEST_DENIED", component="inventory-ui"),
                  event("SEPARATION_OF_DUTIES_DENIED", component="inventory-ui")]
    m7 = metrics.compute(audit_rows, [])["m7_denials"]
    assert m7["refused_requests"] == 2
    assert m7["by_component"] == {"agent-gateway": 1, "inventory-ui": 1}
    assert m7["by_control"] == {"AUTHORIZATION_DENIED": 1, "SEPARATION_OF_DUTIES_DENIED": 1}


def test_time_to_approval_is_measured_per_order():
    rows = [event("PURCHASE_ORDER_SUBMITTED", "2026-12-17T10:00:00+00:00", po_id="PO-1"),
            event("PURCHASE_ORDER_APPROVED", "2026-12-17T10:05:00+00:00", po_id="PO-1"),
            event("PURCHASE_ORDER_SUBMITTED", "2026-12-17T10:00:00+00:00", po_id="PO-2")]
    m6 = metrics.compute(rows, [])["m6_approval"]
    assert m6 == {"submitted": 2, "approved": 1, "approval_rate": 0.5,
                  "time_to_approval_p50_s": 300.0, "time_to_approval_p95_s": 300.0}


def test_tokens_per_order_come_from_genai_span_attributes():
    model_span = {"attributes": {"gen_ai.usage.input_tokens": 900, "gen_ai.usage.output_tokens": 100}}
    report = metrics.compute([event("PURCHASE_ORDER_APPROVED", po_id="PO-1")], [model_span])
    assert report["m4_tokens"] == {"tokens": 1000, "orders": 1, "tokens_per_order": 1000.0}


def test_a_torn_last_line_does_not_hide_the_rest(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"event": "A"}\n{"event": "B"}\n{"event": "C', encoding="utf-8")
    assert [e["event"] for e in metrics.load_jsonl(path)] == ["A", "B"]
