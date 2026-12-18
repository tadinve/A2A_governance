"""Separation of duties (GOV-11): whoever requests a purchase order may not decide it.

Both approval points are covered: the purchasing UI (the approval point locally
and on Cloud Run) and the Zoho emulator's human approval route. Each refusal has
a positive control beside it, so a test cannot pass merely because decisions are
broken outright.
"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("INVENTORY_UI_DB", os.path.join(tempfile.mkdtemp(), "t.sqlite3"))

from governance_demo import zoho_app  # noqa: E402
from inventory_ui import app as ui_app  # noqa: E402
from inventory_ui import store  # noqa: E402
from inventory_ui.models import PO_AWAITING_APPROVAL, PO_REJECTED, content_hash  # noqa: E402

APPROVER = ("approver@example.com", "demo-approval-password")
REQUESTER = ("requester@example.com", "demo-requester-password")
VIEWER = ("viewer@example.com", "demo-viewer-password")

DRAFT = {
    "organization_id": "org1", "vendor_id": "v1", "currency": "USD",
    "reference_number": "REF-SOD",
    "lines": [{"item_id": "i1", "sku": "S", "quantity": 70, "rate": 10.0}],
    "total": 700.0,
}


# --- purchasing UI ----------------------------------------------------------

def ui_client(user: tuple[str, str]) -> TestClient:
    client = TestClient(ui_app.app)
    response = client.post("/api/session", data={"email": user[0], "password": user[1]})
    assert response.status_code == 200, response.text
    return client


def awaiting_draft(requested_by: str) -> tuple[str, str]:
    run_id = store.create_run(requested_by, "org1", "SKU", "AWAITING_APPROVAL", "direct")
    draft_id = store.create_draft(run_id, "org1", DRAFT, content_hash(DRAFT))
    return run_id, draft_id


def decide(client: TestClient, draft_id: str, action: str):
    return client.post(f"/api/purchase-orders/{draft_id}/{action}",
                       json={"expected_version": 1, "expected_content_hash": content_hash(DRAFT)})


def test_an_approver_cannot_approve_an_order_they_requested():
    run_id, draft_id = awaiting_draft(APPROVER[0])
    response = decide(ui_client(APPROVER), draft_id, "approve")
    assert response.status_code == 403
    assert "Separation of duties" in response.json()["detail"]
    assert store.get_draft(draft_id)["state"] == PO_AWAITING_APPROVAL
    assert any(a["step"] == "separation_of_duties_denied" for a in store.run_activity(run_id))


def test_an_approver_cannot_reject_an_order_they_requested():
    _, draft_id = awaiting_draft(APPROVER[0])
    assert decide(ui_client(APPROVER), draft_id, "reject").status_code == 403
    assert store.get_draft(draft_id)["state"] == PO_AWAITING_APPROVAL


def test_a_different_approver_can_decide_the_requesters_order():
    """Positive control. Reject rather than approve, so no order is submitted."""
    _, draft_id = awaiting_draft(REQUESTER[0])
    response = decide(ui_client(APPROVER), draft_id, "reject")
    assert response.status_code == 200, response.text
    assert store.get_draft(draft_id)["state"] == PO_REJECTED


def test_a_requester_without_the_approver_role_cannot_decide():
    _, draft_id = awaiting_draft(REQUESTER[0])
    assert decide(ui_client(REQUESTER), draft_id, "approve").status_code == 403


def test_the_approval_queue_lists_other_peoples_requests_and_not_your_own():
    theirs, _ = awaiting_draft(REQUESTER[0])
    mine, _ = awaiting_draft(APPROVER[0])
    queue = ui_client(APPROVER).get("/api/approvals/pending")
    assert queue.status_code == 200
    listed = {r["run_id"] for r in queue.json()["runs"]}
    assert theirs in listed
    assert mine not in listed


def test_an_approver_may_read_the_run_but_another_non_approver_may_not():
    run_id, _ = awaiting_draft(REQUESTER[0])
    read = ui_client(APPROVER).get(f"/api/runs/{run_id}")
    assert read.status_code == 200
    assert read.json()["requested_by"] == REQUESTER[0]
    assert ui_client(VIEWER).get(f"/api/runs/{run_id}").status_code == 404


# --- Zoho emulator ----------------------------------------------------------

ORG = zoho_app.ORGANIZATION_ID
CONNECTOR = "zoho-procurement-connector"


@pytest.fixture
def zoho():
    zoho_app.PURCHASE_ORDERS.clear()
    zoho_app.IDEMPOTENCY.clear()
    zoho_app.SESSIONS.clear()
    return TestClient(zoho_app.app)


def pending_po(client: TestClient, requested_by: str) -> dict:
    clients = zoho_app.load_json("zoho_oauth_clients.json")
    token = client.post("/oauth/v2/token", data={
        "grant_type": "refresh_token", "client_id": CONNECTOR,
        "client_secret": clients[CONNECTOR]["client_secret"],
        "refresh_token": clients[CONNECTOR]["refresh_token"],
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}", "X-Requested-By": requested_by}
    item = next(iter(zoho_app.ITEMS.values()))
    created = client.post(f"/api/v1/purchaseorders?organization_id={ORG}", headers=headers, json={
        "vendor_id": zoho_app.VENDOR["vendor_id"], "reference_number": "sod-ref",
        "line_items": [{"item_id": item["item_id"], "quantity": 10, "rate": item["purchase_rate"]}],
    })
    assert created.status_code == 200, created.text
    po = created.json()["purchaseorder"]
    client.post(f"/api/v1/purchaseorders/{po['purchaseorder_id']}/submit?organization_id={ORG}",
                headers=headers)
    assert client.post("/ui/login", data={"email": APPROVER[0], "password": APPROVER[1]}).status_code == 200
    return po


def test_zoho_refuses_approval_by_the_human_who_requested_the_order(zoho):
    po = pending_po(zoho, requested_by=APPROVER[0])
    response = zoho.post(f"/ui/purchaseorders/{po['purchaseorder_id']}/approve",
                         json={"expected_draft_hash": po["draft_hash"]})
    assert response.status_code == 403
    assert zoho_app.PURCHASE_ORDERS[po["purchaseorder_id"]]["approval_status"] != "approved"


def test_zoho_lets_a_different_human_approve(zoho):
    po = pending_po(zoho, requested_by="demo-user")
    response = zoho.post(f"/ui/purchaseorders/{po['purchaseorder_id']}/approve",
                         json={"expected_draft_hash": po["draft_hash"]})
    assert response.status_code == 200, response.text
    assert zoho_app.PURCHASE_ORDERS[po["purchaseorder_id"]]["approval_status"] == "approved"
