"""One contract, two backends: the purchasing UI's store on SQLite (local) and Firestore (Cloud Run).

Design rule: no state inside compute. On Cloud Run the UI keeps its state in
Firestore; locally in SQLite. The application cannot tell them apart only if
both keep the same guarantees, so every test here runs against both: SQLite on
a temp file, Firestore through the in-memory document store that has its
semantics (create() fails if the document exists; transactions are isolated).
"""
from __future__ import annotations

import json
import threading

import pytest

from governance_demo import docstore
from inventory_ui import store, store_sqlite
from inventory_ui.models import PO_APPROVED, PO_AWAITING_APPROVAL

RUN_KEYS = {"run_id", "subject", "org_id", "scope_sku", "state", "mode", "stock_json",
            "error", "created_at", "updated_at"}
DRAFT_KEYS = {"draft_id", "run_id", "version", "state", "org_id", "payload_json", "content_hash",
              "provider_po_id", "provider_number", "provider_status", "error", "created_at", "updated_at"}
PAYLOAD = {"organization_id": "org1", "reference_number": "REF-1", "total": 700.0,
           "lines": [{"item_id": "i1", "sku": "S", "quantity": 70, "rate": 10.0}]}


@pytest.fixture(params=["sqlite", "firestore"])
def backend(request, monkeypatch, tmp_path):
    monkeypatch.setenv("INVENTORY_UI_STORE", request.param)
    if request.param == "sqlite":
        monkeypatch.setattr(store_sqlite, "DB_PATH", tmp_path / "ui.sqlite3")
        monkeypatch.setattr(store_sqlite, "_local", threading.local())
    else:
        docstore.use(docstore.MemoryDocStore())
    yield request.param
    docstore.use(None)


def new_draft(subject="req@example.com"):
    run_id = store.create_run(subject, "org1", "SKU", "DRAFTING", "direct")
    return run_id, store.create_draft(run_id, "org1", PAYLOAD, "hash-1")


def test_backend_is_selected_by_the_environment(backend):
    assert store.backend_name() == backend


def test_records_have_the_same_shape_on_both_backends(backend):
    run_id, draft_id = new_draft()
    assert set(store.get_run(run_id)) == RUN_KEYS
    assert set(store.get_draft(draft_id)) == DRAFT_KEYS
    assert json.loads(store.get_draft(draft_id)["payload_json"]) == PAYLOAD
    assert store.get_run("run_missing") is None and store.get_draft("po_missing") is None


def test_run_state_stock_and_error_are_kept(backend):
    run_id = store.create_run("a@x", "org1", "SKU", "DRAFTING", "direct")
    store.set_run_state(run_id, "FAILED", stock={"on_hand": 3}, error="boom")
    run = store.get_run(run_id)
    assert (run["state"], json.loads(run["stock_json"]), run["error"]) == ("FAILED", {"on_hand": 3}, "boom")


def test_the_active_run_is_the_callers_newest_unfinished_one(backend):
    finished = store.create_run("a@x", "org1", "SKU", "DRAFTING", "direct")
    store.set_run_state(finished, "COMPLETE")
    assert store.active_run_for("a@x", "SKU") is None
    first = store.create_run("a@x", "org1", "SKU", "DRAFTING", "direct")
    newest = store.create_run("a@x", "org1", "SKU", "AWAITING_APPROVAL", "direct")
    store.create_run("b@x", "org1", "SKU", "DRAFTING", "direct")          # someone else's
    store.create_run("a@x", "org1", "OTHER", "DRAFTING", "direct")        # another scope
    assert store.active_run_for("a@x", "SKU")["run_id"] in {first, newest}
    assert store.active_run_for("a@x", "SKU")["run_id"] == newest


def test_the_approval_queue_never_shows_the_callers_own_runs(backend):
    mine = store.create_run("approver@x", "org1", "SKU", "AWAITING_APPROVAL", "direct")
    theirs = store.create_run("req@x", "org1", "SKU", "AWAITING_APPROVAL", "direct")
    store.create_run("req@x", "org1", "SKU", "DRAFTING", "direct")
    queue = [r["run_id"] for r in store.runs_awaiting_approval("approver@x")]
    assert queue == [theirs] and mine not in queue


def test_activity_is_returned_in_order(backend):
    run_id = store.create_run("a@x", "org1", "SKU", "DRAFTING", "direct")
    for step in ("check_started", "drafted", "approved"):
        store.log(run_id, step, f"detail {step}")
    assert [a["step"] for a in store.run_activity(run_id)] == ["check_started", "drafted", "approved"]
    assert set(store.run_activity(run_id)[0]) == {"at", "step", "detail"}


def test_drafts_for_a_run_in_creation_order(backend):
    run_id, first = new_draft()
    second = store.create_draft(run_id, "org1", PAYLOAD, "hash-2")
    assert [d["draft_id"] for d in store.drafts_for_run(run_id)] == [first, second]


def test_a_transition_checks_state_and_version(backend):
    _, draft_id = new_draft()
    with pytest.raises(store.Conflict):
        store.transition_draft(draft_id, expected_state="PLACED", new_state=PO_APPROVED)
    with pytest.raises(store.Conflict):
        store.transition_draft(draft_id, expected_state=PO_AWAITING_APPROVAL, new_state=PO_APPROVED,
                               expected_version=2)
    with pytest.raises(store.Conflict):
        store.transition_draft("po_missing", expected_state=PO_AWAITING_APPROVAL, new_state=PO_APPROVED)
    done = store.transition_draft(draft_id, expected_state=PO_AWAITING_APPROVAL, new_state=PO_APPROVED,
                                  expected_version=1, provider_number="PO-9")
    assert (done["state"], done["provider_number"]) == (PO_APPROVED, "PO-9")


def test_concurrent_decisions_have_exactly_one_winner(backend):
    _, draft_id = new_draft()
    wins, losses = [], []

    def decide():
        try:
            store.transition_draft(draft_id, expected_state=PO_AWAITING_APPROVAL, new_state=PO_APPROVED)
            wins.append(1)
        except store.Conflict:
            losses.append(1)

    threads = [threading.Thread(target=decide) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert (len(wins), len(losses)) == (1, 9)


def test_one_decision_per_draft_version(backend):
    run_id, draft_id = new_draft()
    kwargs = dict(run_id=run_id, draft_id=draft_id, draft_version=1, org_id="org1",
                  subject="approver@x", content_hash_value="hash-1", snapshot=PAYLOAD, ttl_seconds=60)
    store.record_approval(decision="approved", **kwargs)
    with pytest.raises(store.Conflict):
        store.record_approval(decision="rejected", **kwargs)
    approval = store.approval_for(draft_id, 1)
    assert approval["decision"] == "approved" and approval["expires_at"] > approval["created_at"]
    assert store.approval_for(draft_id, 2) is None


def test_a_submission_is_claimed_exactly_once_even_under_concurrency(backend):
    _, draft_id = new_draft()
    key = f"submit:{draft_id}:v1"
    results = []
    threads = [threading.Thread(target=lambda: results.append(store.claim_submission(draft_id, 1, key)))
               for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(is_new for _, is_new in results) == 1
    assert len({sid for sid, _ in results}) == 1, "every loser is told the winner's submission id"
    submission_id = results[0][0]
    store.finish_submission(submission_id, "SUBMITTED", provider_po_id="PO-1")
    record = store.submission_for(key)
    assert (record["state"], record["provider_po_id"]) == ("SUBMITTED", "PO-1")
    assert store.submission_for("submit:none:v1") is None


def test_keys_with_slashes_are_safe_document_ids(backend):
    _, draft_id = new_draft()
    key = "submit/with/slashes"
    assert store.claim_submission(draft_id, 1, key)[1] is True
    assert store.claim_submission(draft_id, 1, key)[1] is False
    assert store.submission_for(key)["idempotency_key"] == key
