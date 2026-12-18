"""Resilience under injected faults: lost responses, unreadable state, flapping Zoho.

A fake Zoho that keeps real state (orders persist across calls) lets each test
inject one failure at one point and check the business outcome, not just the
exception: how many purchase orders exist afterwards.
"""
from __future__ import annotations

import pytest

from governance_demo import golden

REF = "A2A-OP-0001"


class FakeZoho:
    """Stateful stand-in for the Zoho connector, with the real trimmed/full split:
    list results carry no reference_number, so lookups must re-read each order."""

    PROCUREWRITE = "procurewrite"
    INVREAD = "invread"

    def __init__(self):
        self.orders: dict[str, dict] = {}
        self.fail_create_after_commit = 0   # create succeeds in Zoho, response is lost
        self.fail_list = 0                  # listing open orders fails
        self.fail_submit = 0                # submit fails after a successful create

    def list_item_purchase_orders(self, org, item_id):
        if self.fail_list:
            self.fail_list -= 1
            raise ConnectionError("Zoho list timed out")
        return [{"purchaseorder_id": po_id, "reference_number": None} for po_id in self.orders]

    def get_purchase_order(self, org, po_id, server=None):
        return dict(self.orders[po_id])

    def create_purchase_order(self, org, body):
        po_id = f"PO-{len(self.orders) + 1}"
        self.orders[po_id] = {"purchaseorder_id": po_id, "status": "draft", **body}
        if self.fail_create_after_commit:
            self.fail_create_after_commit -= 1
            raise ConnectionError("response lost after Zoho committed the order")
        return dict(self.orders[po_id])

    def submit_purchase_order(self, org, po_id):
        if self.fail_submit:
            self.fail_submit -= 1
            raise ConnectionError("submit timed out")
        self.orders[po_id]["status"] = "pending_approval"
        return dict(self.orders[po_id])


@pytest.fixture
def world(monkeypatch):
    gov = golden.governance_module()
    zoho = FakeZoho()
    monkeypatch.setattr(gov, "zoho_mcp", zoho)
    monkeypatch.setattr(gov, "organization_id", lambda: "org-1")
    monkeypatch.delenv("WRITES_PAUSED", raising=False)
    return gov, zoho


def create(gov):
    return gov.create_draft(item_id="i1", quantity=73, rate=245.0, vendor_id="v1", reference_number=REF)


def test_a_retry_after_a_lost_response_finds_the_original_order(world):
    gov, zoho = world
    zoho.fail_create_after_commit = 1
    with pytest.raises(ConnectionError):
        create(gov)                       # Zoho committed it; we never heard back
    assert len(zoho.orders) == 1
    retried = create(gov)                 # the caller retries with the same operation id
    assert retried["idempotent_replay"] is True
    assert len(zoho.orders) == 1, "a lost response must never become a second purchase order"


def test_when_existing_orders_cannot_be_read_nothing_is_created(world):
    gov, zoho = world
    zoho.fail_list = 1
    with pytest.raises(gov.ZohoPolicyError, match="Refusing to create a possible duplicate"):
        create(gov)
    assert zoho.orders == {}


def test_a_flapping_connection_settles_to_exactly_one_order(world):
    """Lost response, then an unreadable list, then success: still one order."""
    gov, zoho = world
    zoho.fail_create_after_commit = 1
    with pytest.raises(ConnectionError):
        create(gov)
    zoho.fail_list = 1
    with pytest.raises(gov.ZohoPolicyError):
        create(gov)
    assert create(gov)["idempotent_replay"] is True
    assert len(zoho.orders) == 1


def test_a_failed_submit_after_create_still_returns_the_real_order(world):
    gov, zoho = world
    zoho.fail_submit = 1
    order = create(gov)
    assert order["purchaseorder_id"] == "PO-1"
    assert order["idempotent_replay"] is False
    assert len(zoho.orders) == 1


def test_ten_retries_of_one_business_request_create_one_order(world):
    gov, zoho = world
    results = [create(gov) for _ in range(10)]
    assert len(zoho.orders) == 1
    assert sum(not r["idempotent_replay"] for r in results) == 1


# --- retries versus new intents (Jamie's review, 2026-12-18) ---------------

def create_for(gov, intent, quantity=73):
    reference = f"A2A-{gov.operation_id('demo-user', intent, 'DEMO-WIDGET-A', quantity)}"
    return gov.create_draft(item_id="i1", quantity=quantity, rate=245.0, vendor_id="v1",
                            reference_number=reference)


def test_twenty_retries_of_one_intent_create_one_order(world):
    gov, zoho = world
    results = [create_for(gov, "intent-A") for _ in range(20)]
    assert len(zoho.orders) == 1
    assert sum(not r["idempotent_replay"] for r in results) == 1


def test_two_independent_identical_intents_create_two_orders(world):
    """Same human, SKU and quantity, asked for twice: two orders, not a replay."""
    gov, zoho = world
    first = create_for(gov, "intent-A")
    second = create_for(gov, "intent-B")
    assert len(zoho.orders) == 2
    assert first["purchaseorder_id"] != second["purchaseorder_id"]
    assert second["idempotent_replay"] is False


def test_a_reorder_after_the_first_order_is_received_is_a_new_order(world):
    """The old key merged this into the received order and left the shelf empty."""
    gov, zoho = world
    first = create_for(gov, "intent-A")
    zoho.orders[first["purchaseorder_id"]]["status"] = "received"
    later = create_for(gov, "intent-later")
    assert later["idempotent_replay"] is False
    assert len(zoho.orders) == 2


def test_retrying_an_intent_whose_order_was_rejected_does_not_raise_it_again(world):
    """The approver's decision is final for that intent: the retry gets the
    rejected order back. A new request from the human is a new intent."""
    gov, zoho = world
    first = create_for(gov, "intent-A")
    zoho.orders[first["purchaseorder_id"]]["status"] = "rejected"
    retried = create_for(gov, "intent-A")
    assert retried["idempotent_replay"] is True
    assert retried["status"] == "rejected"
    assert len(zoho.orders) == 1
    assert create_for(gov, "intent-B")["idempotent_replay"] is False
    assert len(zoho.orders) == 2


# --- the check-then-create race, closed by a Firestore claim -------------------
# Two simultaneous identical requests can both look up the reference, both find
# nothing, and both create. A claim written with create() (fails if it exists),
# in Firestore so every agent instance sees it, lets exactly one proceed.

class AlreadyExists(Exception):
    """Named like google.api_core.exceptions.AlreadyExists."""


class FakeClaims:
    def __init__(self, down=False):
        self.docs, self.down = {}, down

    def document(self, doc_id):
        claims = self

        class Doc:
            def create(self, data):
                if claims.down:
                    raise ConnectionError("Firestore unavailable")
                if doc_id in claims.docs:
                    raise AlreadyExists(doc_id)
                claims.docs[doc_id] = dict(data)

            def update(self, fields):
                claims.docs[doc_id].update(fields)

        return Doc()


@pytest.fixture
def claimed_world(world, monkeypatch):
    gov, zoho = world
    claims = FakeClaims()
    monkeypatch.setattr(gov, "_operation_claims", lambda: claims)
    return gov, zoho, claims


def test_a_simultaneous_identical_request_cannot_create_a_second_order(claimed_world):
    gov, zoho, claims = claimed_world
    second = {}
    real_create = zoho.create_purchase_order

    def create_while_another_request_arrives(org, body):
        # The second request runs between the first's claim and its Zoho create:
        # exactly the window in which both used to find nothing and both create.
        try:
            create(gov)
        except gov.ZohoPolicyError as refused:
            second["refused"] = str(refused)
        return real_create(org, body)

    zoho.create_purchase_order = create_while_another_request_arrives
    first = create(gov)
    assert "already being created by another request" in second["refused"]
    assert len(zoho.orders) == 1 and first["idempotent_replay"] is False
    assert claims.docs[REF]["state"] == "CREATED"
    assert claims.docs[REF]["purchaseorder_id"] == first["purchaseorder_id"]


def test_after_the_first_lands_the_same_request_is_a_replay(claimed_world):
    gov, zoho, _ = claimed_world
    first = create(gov)
    again = create(gov)
    assert again["idempotent_replay"] is True
    assert again["purchaseorder_id"] == first["purchaseorder_id"] and len(zoho.orders) == 1


def test_if_the_claim_cannot_be_written_nothing_is_created(world, monkeypatch):
    gov, zoho = world
    monkeypatch.setattr(gov, "_operation_claims", lambda: FakeClaims(down=True))
    with pytest.raises(gov.ZohoPolicyError, match="Could not claim"):
        create(gov)
    assert zoho.orders == {}


def test_claims_are_off_unless_configured(monkeypatch):
    gov = golden.governance_module()
    monkeypatch.delenv("OPERATION_CLAIMS", raising=False)
    assert gov._operation_claims() is None
