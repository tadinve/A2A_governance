"""Resilience: an operator can stop every purchase-order write at runtime (GOV-15).

Proves the switch holds at both write points (the UI's approval and the
Procurement MCP's create tool), that reads and rejections still work while
paused, that only an operator may pull it, and that it fails closed.
"""
from __future__ import annotations

import json
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("INVENTORY_UI_DB", os.path.join(tempfile.mkdtemp(), "t.sqlite3"))

from governance_demo import audit, killswitch, procurement_mcp_app  # noqa: E402
from inventory_ui import app as ui_app  # noqa: E402
from inventory_ui import store  # noqa: E402
from inventory_ui.models import PO_AWAITING_APPROVAL, PO_REJECTED, content_hash  # noqa: E402

DRAFT = {"organization_id": "org1", "vendor_id": "v1", "currency": "USD", "reference_number": "REF-KS",
         "lines": [{"item_id": "i1", "sku": "S", "quantity": 5, "rate": 1.0}], "total": 5.0}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("KILL_SWITCH_FILE", str(tmp_path / "writes_paused"))
    monkeypatch.delenv("WRITES_PAUSED", raising=False)
    monkeypatch.setattr(audit, "EVIDENCE_DIR", tmp_path)
    return tmp_path


def events(tmp_path) -> list[dict]:
    path = tmp_path / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- the switch itself ---------------------------------------------------------

def test_writes_are_allowed_by_default():
    assert killswitch.status() == {"paused": False}
    killswitch.guard("test")   # does not raise


def test_a_pause_needs_a_reason():
    with pytest.raises(ValueError):
        killswitch.pause("operator@example.com", "  ")


def test_pause_and_resume_are_audited_with_who_and_why(isolated):
    killswitch.pause("operator@example.com", "duplicate orders under investigation")
    state = killswitch.status()
    assert state["paused"] and state["by"] == "operator@example.com"
    killswitch.resume("operator@example.com")
    assert killswitch.status() == {"paused": False}
    names = [e["event"] for e in events(isolated)]
    assert names == ["WRITES_PAUSED", "WRITES_RESUMED"]
    assert events(isolated)[0]["reason"] == "duplicate orders under investigation"


def test_a_refused_write_is_audited(isolated):
    killswitch.pause("op", "incident")
    with pytest.raises(killswitch.WritesPaused):
        killswitch.guard("zoho-procurement-mcp", tool="create_purchase_order_draft")
    assert events(isolated)[-1]["event"] == "WRITE_REFUSED_PAUSED"


def test_a_corrupted_pause_record_still_pauses(isolated):
    (isolated / "writes_paused").write_text("{not json")
    assert killswitch.status()["paused"] is True


def test_a_deploy_time_pause_cannot_be_lifted_at_runtime(monkeypatch):
    monkeypatch.setenv("WRITES_PAUSED", "true")
    assert killswitch.status()["source"] == "environment"
    with pytest.raises(RuntimeError):
        killswitch.resume("op")


# --- the UI write point ----------------------------------------------------------

def ui(email: str, password: str) -> TestClient:
    client = TestClient(ui_app.app)
    assert client.post("/api/session", data={"email": email, "password": password}).status_code == 200
    return client


APPROVER = ("approver@example.com", "demo-approval-password")
OPERATOR = ("operator@example.com", "demo-operator-password")


def awaiting() -> str:
    run_id = store.create_run("requester@example.com", "org1", "SKU", "AWAITING_APPROVAL", "direct")
    return store.create_draft(run_id, "org1", DRAFT, content_hash(DRAFT))


def decide(client, draft_id, action):
    return client.post(f"/api/purchase-orders/{draft_id}/{action}",
                       json={"expected_version": 1, "expected_content_hash": content_hash(DRAFT)})


def test_approval_is_refused_while_paused_and_the_draft_waits():
    killswitch.pause("operator@example.com", "incident")
    draft_id = awaiting()
    response = decide(ui(*APPROVER), draft_id, "approve")
    assert response.status_code == 503
    assert "paused" in response.json()["detail"]
    assert store.get_draft(draft_id)["state"] == PO_AWAITING_APPROVAL


def test_rejection_still_works_while_paused():
    """Rejecting writes nothing to Zoho, so the switch must not block it."""
    killswitch.pause("operator@example.com", "incident")
    draft_id = awaiting()
    assert decide(ui(*APPROVER), draft_id, "reject").status_code == 200
    assert store.get_draft(draft_id)["state"] == PO_REJECTED


def test_only_an_operator_may_pull_the_switch():
    approver = ui(*APPROVER)
    assert approver.post("/api/operations/writes/pause", json={"reason": "x"}).status_code == 403
    operator = ui(*OPERATOR)
    assert operator.post("/api/operations/writes/pause", json={"reason": "incident"}).json()["paused"] is True
    assert approver.get("/api/operations/writes").json()["paused"] is True   # anyone signed in may look
    assert operator.post("/api/operations/writes/resume").json() == {"paused": False}


def test_an_operator_is_not_an_approver():
    draft_id = awaiting()
    assert decide(ui(*OPERATOR), draft_id, "approve").status_code == 403


# --- the MCP write point ----------------------------------------------------------

def test_the_procurement_mcp_refuses_to_create_while_paused_without_calling_zoho(monkeypatch):
    monkeypatch.setattr(procurement_mcp_app, "decode_token", lambda token, audience: {"sub": "demo-user"})
    monkeypatch.setattr(procurement_mcp_app, "current_actor", lambda claims: "procurement-agent")
    monkeypatch.setattr(procurement_mcp_app, "scopes", lambda claims: {"purchaseorder.create"})

    def no_network(*_a, **_k):
        raise AssertionError("Zoho was contacted while writes were paused")

    monkeypatch.setattr(procurement_mcp_app, "shared_async_client", no_network)
    killswitch.pause("operator@example.com", "incident")
    response = TestClient(procurement_mcp_app.app).post(
        "/mcp", headers={"Authorization": "Bearer x", "X-Gateway-Verified": "true"},
        json={"jsonrpc": "2.0", "method": "tools/call", "id": 1,
              "params": {"name": "create_purchase_order_draft", "arguments": {"idempotency_key": "k"}}})
    assert response.status_code == 503


# --- the agents' write point (deploy-time switch) ----------------------------------

def test_the_agents_refuse_to_create_while_writes_paused_at_deploy_time(monkeypatch):
    from governance_demo import golden

    gov = golden.governance_module()   # the shared cloud/*/governance.py

    def no_zoho(*_a, **_k):
        raise AssertionError("Zoho was contacted while writes were paused")

    monkeypatch.setattr(gov, "organization_id", no_zoho)
    monkeypatch.setenv("WRITES_PAUSED", "true")
    with pytest.raises(gov.ZohoPolicyError, match="paused"):
        gov.create_draft(item_id="i1", quantity=5, rate=1.0, vendor_id="v1", reference_number="r1")


# --- on Cloud Run the pause record lives in Firestore --------------------------
# Design rule: no state inside compute. A pause stored as a file on the UI
# instance vanished when the instance scaled to zero, resuming writes silently.

@pytest.fixture
def firestore_switch(monkeypatch):
    from governance_demo import docstore
    monkeypatch.setenv("KILL_SWITCH_STORE", "firestore")
    shared = docstore.MemoryDocStore()
    docstore.use(shared)
    yield shared
    docstore.use(None)


def test_in_firestore_mode_a_pause_round_trips_and_leaves_no_file(firestore_switch, isolated):
    assert killswitch.status() == {"paused": False}
    killswitch.pause("operator@example.com", "incident 42")
    assert killswitch.status()["paused"] is True
    assert firestore_switch.get("ops", "writes_paused")["reason"] == "incident 42"
    assert not (isolated / "writes_paused").exists(), "nothing written to the instance disk"
    killswitch.resume("operator@example.com")
    assert killswitch.status() == {"paused": False}


def test_a_pause_survives_the_instance_going_away(firestore_switch):
    """A new instance (fresh process state) sees the same pause: it is in Firestore."""
    from governance_demo import docstore
    killswitch.pause("operator@example.com", "survives scale to zero")
    docstore.use(firestore_switch)          # what a new instance would connect to
    assert killswitch.status()["reason"] == "survives scale to zero"


def test_an_unreadable_pause_store_fails_closed(monkeypatch):
    from governance_demo import docstore

    class Down(docstore.MemoryDocStore):
        def get(self, collection, doc_id):
            raise ConnectionError("Firestore unavailable")

    monkeypatch.setenv("KILL_SWITCH_STORE", "firestore")
    docstore.use(Down())
    try:
        state = killswitch.status()
        assert state["paused"] is True and state["source"] == "unknown"
        with pytest.raises(killswitch.WritesPaused):
            killswitch.guard("test-component")
    finally:
        docstore.use(None)
