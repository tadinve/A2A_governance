"""Durable state for runs, drafts, approvals, and submission attempts.

The application layer calls only these functions. The backend is chosen by
INVENTORY_UI_STORE:

* ``firestore`` -- on Cloud Run (set by cloud/deploy_inventory_ui.sh). Design
  rule: no state inside compute. The service scales to zero and is replaced on
  every revision, so its state lives in Firestore (store_firestore.py), which
  bills per operation and storage with no idle compute.
* ``sqlite`` (default) -- local development and tests (store_sqlite.py).

Both keep the same guarantees -- one decision per draft version, one
submission per idempotency key, transitions that exactly one caller wins --
and tests/test_store_contract.py runs one suite against both.

What must never be the source of truth: process memory, one long-running
request, the instance's disk on Cloud Run, or anything in the browser.
"""
from __future__ import annotations

import os
from typing import Any


class Conflict(Exception):
    """A transition lost a race, or was attempted from the wrong state."""


def backend_name() -> str:
    return os.getenv("INVENTORY_UI_STORE", "sqlite").strip().lower()


def _impl():
    if backend_name() == "firestore":
        from . import store_firestore
        return store_firestore
    from . import store_sqlite
    return store_sqlite


def log(run_id: str, step: str, detail: str = "") -> None:
    _impl().add_activity(run_id, step, detail)
    # The same event goes to the shared audit stream (stdout -> Cloud Logging),
    # with the trace id, so UI decisions are searchable and countable alongside
    # every other component's. The activity log is for the page; this is for
    # operators.
    try:
        from governance_demo import audit

        audit.record("inventory-ui", step.upper(), run_id=run_id, detail=audit.scrub_urls(detail))
    except Exception:
        pass


def active_run_for(subject: str, scope_sku: str) -> dict[str, Any] | None:
    """The caller's one active run for this scope; repeated clicks return it."""
    return _impl().active_run_for(subject, scope_sku)


def runs_awaiting_approval(exclude_subject: str) -> list[dict[str, Any]]:
    """Runs waiting on a decision, never the caller's own (separation of duties, GOV-11)."""
    return _impl().runs_awaiting_approval(exclude_subject)


def create_run(subject: str, org_id: str, scope_sku: str, state: str, mode: str) -> str:
    return _impl().create_run(subject, org_id, scope_sku, state, mode)


def set_run_state(run_id: str, state: str, *, stock: dict | None = None, error: str | None = None) -> None:
    _impl().set_run_state(run_id, state, stock=stock, error=error)


def get_run(run_id: str) -> dict[str, Any] | None:
    return _impl().get_run(run_id)


def run_activity(run_id: str) -> list[dict[str, Any]]:
    return _impl().run_activity(run_id)


def create_draft(run_id: str, org_id: str, payload: dict, content_hash_value: str) -> str:
    return _impl().create_draft(run_id, org_id, payload, content_hash_value)


def get_draft(draft_id: str) -> dict[str, Any] | None:
    return _impl().get_draft(draft_id)


def drafts_for_run(run_id: str) -> list[dict[str, Any]]:
    return _impl().drafts_for_run(run_id)


def transition_draft(draft_id: str, *, expected_state: str, new_state: str,
                     expected_version: int | None = None,
                     provider_po_id: str | None = None,
                     provider_number: str | None = None,
                     provider_status: str | None = None,
                     error: str | None = None) -> dict[str, Any]:
    """Move a draft between states, atomically and exactly once; the loser gets Conflict."""
    return _impl().transition_draft(
        draft_id, expected_state=expected_state, new_state=new_state,
        expected_version=expected_version, provider_po_id=provider_po_id,
        provider_number=provider_number, provider_status=provider_status, error=error)


def record_approval(*, run_id: str, draft_id: str, draft_version: int, org_id: str,
                    subject: str, decision: str, content_hash_value: str,
                    snapshot: dict, ttl_seconds: int) -> str:
    """Write an immutable decision; a second one for the same draft version is a Conflict."""
    return _impl().record_approval(
        run_id=run_id, draft_id=draft_id, draft_version=draft_version, org_id=org_id,
        subject=subject, decision=decision, content_hash_value=content_hash_value,
        snapshot=snapshot, ttl_seconds=ttl_seconds)


def approval_for(draft_id: str, draft_version: int) -> dict[str, Any] | None:
    return _impl().approval_for(draft_id, draft_version)


def claim_submission(draft_id: str, draft_version: int, idempotency_key: str) -> tuple[str, bool]:
    """Claim the right to submit this exact draft version exactly once.

    Returns (submission_id, is_new). A caller that gets is_new=False must not
    submit: someone else holds the claim, and the provider write may be in flight.
    """
    return _impl().claim_submission(draft_id, draft_version, idempotency_key)


def finish_submission(submission_id: str, state: str, *,
                      provider_po_id: str | None = None, error: str | None = None) -> None:
    _impl().finish_submission(submission_id, state, provider_po_id=provider_po_id, error=error)


def submission_for(idempotency_key: str) -> dict[str, Any] | None:
    return _impl().submission_for(idempotency_key)
