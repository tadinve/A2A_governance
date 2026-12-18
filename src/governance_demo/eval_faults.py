"""Named defects for the evaluation drill: break the code under test, on purpose.

A scheduled evaluation that has never been seen to fail proves nothing. Each
fault here re-introduces a real class of defect into the shared governance
module *inside the evaluation process only* (the deployed agents are untouched),
so the drill can show the whole loop: the run fails, the alert fires, the
fault is removed, the next run recovers.

    EVAL_INJECT_FAULT=double_buy uv run python scripts/eval_job.py

The same three defects are asserted case by case in tests/test_golden_dataset.py.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from . import golden

# Which golden cases each fault is known to break (kept in step by a test).
EXPECTED_FAILURES = {
    "double_buy": {"RD-004", "RD-005", "RD-014"},
    "off_by_one": {"RD-002"},
    "po_as_sku": {"SK-004"},
}

DESCRIPTIONS = {
    "double_buy": "inbound stock read as zero, so stock already on order is bought again "
                  "(the live incident behind RD-004)",
    "off_by_one": "reorder at the level instead of below it ('<=' for '<')",
    "po_as_sku": "a purchase order number in the request is taken for a SKU",
}


@contextmanager
def injected(name: str | None) -> Iterator[None]:
    """Apply the named fault for the duration of the block; no-op for None/''."""
    if not name:
        yield
        return
    if name not in EXPECTED_FAILURES:
        raise ValueError(f"unknown fault {name!r}; choose one of {sorted(EXPECTED_FAILURES)}")
    gov = golden.governance_module()
    saved = {"reorder_plan": gov.reorder_plan, "_NOT_A_SKU": gov._NOT_A_SKU}
    original_plan = gov.reorder_plan

    if name == "double_buy":
        def plan(item):
            keep = gov.incoming_quantity
            gov.incoming_quantity = lambda _item: 0.0
            try:
                return original_plan(item)
            finally:
                gov.incoming_quantity = keep
        gov.reorder_plan = plan
    elif name == "off_by_one":
        def plan(item):
            item = dict(item)
            if item.get("reorder_level") is not None:
                item["reorder_level"] = float(item["reorder_level"]) + 1
            return original_plan(item)
        gov.reorder_plan = plan
    elif name == "po_as_sku":
        gov._NOT_A_SKU = ()
    try:
        yield
    finally:
        gov.reorder_plan = saved["reorder_plan"]
        gov._NOT_A_SKU = saved["_NOT_A_SKU"]
