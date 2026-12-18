"""Firestore backend for the purchasing UI's state (Cloud Run).

Design rule: no state inside compute. The UI scales to zero and is replaced on
every revision, so runs, drafts, approvals, submission claims and the activity
log live in Firestore, which bills per operation and storage with no idle
compute. Same functions and the same record shapes as store_sqlite.py, so the
application layer cannot tell them apart (tests/test_store_contract.py runs one
suite against both).

How each guarantee is kept without SQL:

* one decision per draft version: the approval's document id is
  ``{draft_id}:v{version}`` and is written with create(), which fails if it
  exists -- the unique index, as a document id;
* one submission per idempotency key: the submission's document id *is* the
  key, written with create();
* state transitions: a transaction that reads the draft, checks the expected
  state and version, then writes -- the BEGIN IMMEDIATE equivalent.

Queries are equality on one field (automatic indexes, nothing to create at
deploy time); sorting and the remaining filters happen in Python on a handful
of documents.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from governance_demo import docstore

from .models import PO_AWAITING_APPROVAL, RUN_ACTIVE_STATES
from .store import Conflict

RUNS, DRAFTS, APPROVALS, SUBMISSIONS, ACTIVITY = (
    "ui_runs", "ui_drafts", "ui_approvals", "ui_submissions", "ui_activity")

RUN_FIELDS = ("run_id", "subject", "org_id", "scope_sku", "state", "mode", "stock_json",
              "error", "created_at", "updated_at")
DRAFT_FIELDS = ("draft_id", "run_id", "version", "state", "org_id", "payload_json", "content_hash",
                "provider_po_id", "provider_number", "provider_status", "error", "created_at", "updated_at")


def _db():
    return docstore.shared()


def _now() -> float:
    return time.time()


def _shape(doc: dict[str, Any] | None, fields: tuple[str, ...]) -> dict[str, Any] | None:
    """The same keys SQLite returns, missing ones as None."""
    return None if doc is None else {f: doc.get(f) for f in fields}


def add_activity(run_id: str, step: str, detail: str = "") -> None:
    _db().create(ACTIVITY, uuid.uuid4().hex, {
        "run_id": run_id, "at": _now(), "seq": time.time_ns(), "step": step, "detail": detail})


# --- runs -------------------------------------------------------------------

def active_run_for(subject: str, scope_sku: str) -> dict[str, Any] | None:
    runs = [d for _, d in _db().where(RUNS, "subject", subject)
            if d.get("scope_sku") == scope_sku and d.get("state") in RUN_ACTIVE_STATES]
    return _shape(max(runs, key=lambda d: d["created_at"]), RUN_FIELDS) if runs else None


def runs_awaiting_approval(exclude_subject: str) -> list[dict[str, Any]]:
    runs = [d for _, d in _db().where(RUNS, "state", "AWAITING_APPROVAL") if d.get("subject") != exclude_subject]
    return [_shape(d, RUN_FIELDS) for d in sorted(runs, key=lambda d: d["created_at"])]


def create_run(subject: str, org_id: str, scope_sku: str, state: str, mode: str) -> str:
    run_id = f"run_{uuid.uuid4().hex[:16]}"
    now = _now()
    _db().create(RUNS, run_id, {
        "run_id": run_id, "subject": subject, "org_id": org_id, "scope_sku": scope_sku,
        "state": state, "mode": mode, "stock_json": None, "error": None,
        "created_at": now, "updated_at": now})
    return run_id


def set_run_state(run_id: str, state: str, *, stock: dict | None = None, error: str | None = None) -> None:
    fields: dict[str, Any] = {"state": state, "updated_at": _now()}
    if stock is not None:
        fields["stock_json"] = json.dumps(stock)
    if error is not None:
        fields["error"] = error
    try:
        _db().update(RUNS, run_id, fields)
    except KeyError:
        pass   # SQLite's UPDATE of a missing row is a no-op too


def get_run(run_id: str) -> dict[str, Any] | None:
    return _shape(_db().get(RUNS, run_id), RUN_FIELDS)


def run_activity(run_id: str) -> list[dict[str, Any]]:
    rows = sorted((d for _, d in _db().where(ACTIVITY, "run_id", run_id)), key=lambda d: d["seq"])
    return [{"at": d["at"], "step": d["step"], "detail": d.get("detail")} for d in rows]


# --- drafts -----------------------------------------------------------------

def create_draft(run_id: str, org_id: str, payload: dict, content_hash_value: str) -> str:
    draft_id = f"po_{uuid.uuid4().hex[:16]}"
    now = _now()
    _db().create(DRAFTS, draft_id, {
        "draft_id": draft_id, "run_id": run_id, "version": 1, "state": PO_AWAITING_APPROVAL,
        "org_id": org_id, "payload_json": json.dumps(payload), "content_hash": content_hash_value,
        "provider_po_id": None, "provider_number": None, "provider_status": None, "error": None,
        "created_at": now, "updated_at": now})
    return draft_id


def get_draft(draft_id: str) -> dict[str, Any] | None:
    return _shape(_db().get(DRAFTS, draft_id), DRAFT_FIELDS)


def drafts_for_run(run_id: str) -> list[dict[str, Any]]:
    rows = sorted((d for _, d in _db().where(DRAFTS, "run_id", run_id)), key=lambda d: d["created_at"])
    return [_shape(d, DRAFT_FIELDS) for d in rows]


def transition_draft(draft_id: str, *, expected_state: str, new_state: str,
                     expected_version: int | None = None,
                     provider_po_id: str | None = None,
                     provider_number: str | None = None,
                     provider_status: str | None = None,
                     error: str | None = None) -> dict[str, Any]:
    """Read, check, write in one transaction: two concurrent decisions cannot both win."""
    def change(tx):
        current = tx.get(DRAFTS, draft_id)
        if current is None:
            raise Conflict(f"{draft_id} does not exist")
        if current["state"] != expected_state:
            raise Conflict(f"{draft_id} is {current['state']}, expected {expected_state}")
        if expected_version is not None and current["version"] != expected_version:
            raise Conflict(f"{draft_id} is at version {current['version']}, caller expected {expected_version}")
        fields: dict[str, Any] = {"state": new_state, "updated_at": _now()}
        for name, value in (("provider_po_id", provider_po_id), ("provider_number", provider_number),
                            ("provider_status", provider_status), ("error", error)):
            if value is not None:
                fields[name] = value
        tx.update(DRAFTS, draft_id, fields)

    _db().transaction(change)
    return get_draft(draft_id)  # type: ignore[return-value]


# --- approvals (insert only) ------------------------------------------------

def _approval_id(draft_id: str, draft_version: int) -> str:
    return docstore.safe_id(f"{draft_id}:v{int(draft_version)}")


def record_approval(*, run_id: str, draft_id: str, draft_version: int, org_id: str,
                    subject: str, decision: str, content_hash_value: str,
                    snapshot: dict, ttl_seconds: int) -> str:
    approval_id = f"apr_{uuid.uuid4().hex[:16]}"
    now = _now()
    try:
        _db().create(APPROVALS, _approval_id(draft_id, draft_version), {
            "approval_id": approval_id, "run_id": run_id, "draft_id": draft_id,
            "draft_version": draft_version, "org_id": org_id, "subject": subject,
            "decision": decision, "content_hash": content_hash_value,
            "snapshot_json": json.dumps(snapshot), "created_at": now, "expires_at": now + ttl_seconds})
    except docstore.AlreadyExists as exc:
        raise Conflict(f"{draft_id} v{draft_version} already has a decision") from exc
    return approval_id


def approval_for(draft_id: str, draft_version: int) -> dict[str, Any] | None:
    return _db().get(APPROVALS, _approval_id(draft_id, draft_version))


# --- submissions ------------------------------------------------------------

def claim_submission(draft_id: str, draft_version: int, idempotency_key: str) -> tuple[str, bool]:
    """Claim the right to submit this exact draft version exactly once."""
    key = docstore.safe_id(idempotency_key)
    submission_id = f"sub_{uuid.uuid4().hex[:16]}"
    now = _now()
    try:
        _db().create(SUBMISSIONS, key, {
            "submission_id": submission_id, "draft_id": draft_id, "draft_version": draft_version,
            "idempotency_key": idempotency_key, "state": "CLAIMED", "provider_po_id": None,
            "attempts": 1, "error": None, "created_at": now, "updated_at": now})
        return submission_id, True
    except docstore.AlreadyExists:
        existing = _db().get(SUBMISSIONS, key) or {}
        return existing.get("submission_id", ""), False


def finish_submission(submission_id: str, state: str, *,
                      provider_po_id: str | None = None, error: str | None = None) -> None:
    for doc_id, _ in _db().where(SUBMISSIONS, "submission_id", submission_id):
        _db().update(SUBMISSIONS, doc_id, {"state": state, "provider_po_id": provider_po_id,
                                            "error": error, "updated_at": _now()})


def submission_for(idempotency_key: str) -> dict[str, Any] | None:
    return _db().get(SUBMISSIONS, docstore.safe_id(idempotency_key))
