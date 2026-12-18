"""Idempotency on the direct A2A path, and the SKU parsing it depends on.

Two defects these cover, in opposite directions:

* the executor once generated a fresh UUID per attempt and turned it into the
  Zoho reference number, so a retry -- the ordinary consequence of a lost
  response -- created a second real purchase order;
* the fix for that keyed on (human, SKU, quantity) alone, so every later
  identical request was merged into the first order forever, even after it was
  received or rejected (found by Jamie's review, 2026-12-18).

The key is now per purchase intent: retries share it, new intents don't.
"""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "cloud"
_PKG = "a2a_governance_lib"


@pytest.fixture(scope="module")
def governance():
    """Load the agent governance module without the ADK/A2A dependency tree."""
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [str(CLOUD / "procurement_a2a")]  # type: ignore[attr-defined]
        sys.modules[_PKG] = package
        importlib.import_module(f"{_PKG}.zoho_mcp")
        importlib.import_module(f"{_PKG}.governance")
    return sys.modules[f"{_PKG}.governance"]


# One purchase intent, one key -----------------------------------------------

def test_retries_of_one_intent_yield_the_same_operation_id(governance):
    first = governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 73)
    second = governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 73)
    assert first == second


def test_a_retry_cannot_be_told_apart_by_case_or_numeric_type(governance):
    assert (governance.operation_id("demo-user", "inv-1", "demo-widget-a", 73)
            == governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 73.0))


def test_a_new_intent_with_identical_business_fields_yields_a_new_operation_id(governance):
    """Jamie's case: the same human, SKU and quantity, asked for again, is a new order."""
    assert (governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 73)
            != governance.operation_id("demo-user", "inv-2", "DEMO-WIDGET-A", 73))


def test_a_different_order_yields_a_different_operation_id(governance):
    base = governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 73)
    assert governance.operation_id("demo-user", "inv-1", "DEMO-WIDGET-A", 74) != base
    assert governance.operation_id("demo-user", "inv-1", "OTHER-SKU", 73) != base
    # The subject is part of the key: one human's intent id cannot reach another's order.
    assert governance.operation_id("someone-else", "inv-1", "DEMO-WIDGET-A", 73) != base


def test_there_is_no_key_without_an_intent(governance):
    for missing in ("", "  ", None):
        with pytest.raises(ValueError, match="intent id"):
            governance.operation_id("demo-user", missing, "DEMO-WIDGET-A", 73)


def test_the_operation_id_fits_a_zoho_reference_number(governance):
    reference = f"A2A-{governance.operation_id('demo-user', 'inv-1', 'DEMO-WIDGET-A', 73)}"
    assert len(reference) <= 20
    assert reference.replace("-", "").isalnum()


# Both ends derive it the same way -------------------------------------------

def test_the_executor_never_invents_an_identifier_and_refuses_a_write_without_an_intent():
    source = (CLOUD / "procurement_a2a" / "executor.py").read_text()
    assert "uuid" not in source, "a fresh UUID per attempt is what broke idempotency"
    assert 'request.get("intent_id")' in source
    assert "create_po requires an intent_id" in source
    # Computed here from the verified subject, never taken from the caller.
    assert "governance.operation_id(subject, intent, sku, quantity)" in source
    assert 'request.get("operation_id")' not in source
    assert 'reference_number=f"A2A-{operation}"' in source


def test_the_inventory_agent_sends_the_adk_invocation_as_the_intent():
    source = (CLOUD / "inventory_agent" / "agent.py").read_text()
    assert "tool_context: ToolContext" in source
    assert "intent = tool_context.invocation_id" in source
    assert '"intent_id": intent' in source
    # messageId identifies the transmission and must stay unique; only the
    # purchase intent is stable.
    assert 'messageId": str(uuid.uuid4())' in source


def test_create_draft_no_longer_takes_a_key_it_ignores():
    source = (CLOUD / "procurement_a2a" / "governance.py").read_text()
    signature = source.split("def create_draft(")[1].split(")")[0]
    assert "idempotency_key" not in signature


# SKU parsing ----------------------------------------------------------------

def test_a_sentence_naming_the_live_sku_is_understood(governance):
    assert governance.sku_from_text(
        "Stock is low on DEMO-WIDGET-A, order 73 units", "FALLBACK") == "DEMO-WIDGET-A"


def test_the_old_hardcoded_sku_shape_still_parses(governance):
    """The local emulator still uses CK-GPU-42; the pattern must not regress."""
    assert governance.sku_from_text("Check CK-GPU-42", "DEMO-WIDGET-A") == "CK-GPU-42"


def test_a_purchase_order_number_is_not_mistaken_for_a_sku(governance):
    assert governance.sku_from_text("status of PO-1001", "DEMO-WIDGET-A") == "DEMO-WIDGET-A"
    assert governance.sku_from_text("reference A2A-abc123", "DEMO-WIDGET-A") == "DEMO-WIDGET-A"


def test_an_unrecognisable_sentence_falls_back_to_the_configured_sku(governance):
    assert governance.sku_from_text("please reorder something", "DEMO-WIDGET-A") == "DEMO-WIDGET-A"
    assert governance.sku_from_text("", "DEMO-WIDGET-A") == "DEMO-WIDGET-A"
