"""Evaluate: the golden dataset is sound, the gate holds, and the gate can fail.

A golden set that cannot fail is decoration, so the regression tests below
re-introduce real defects (including the double-buy incident) and require the
evaluation to catch them. GOV-13: the dataset cannot shrink or change silently.
"""
from __future__ import annotations

import copy

import pytest

from governance_demo import golden, metrics


@pytest.fixture(scope="module")
def cases():
    return golden.load_cases()


def test_the_golden_dataset_is_sound(cases):
    assert golden.validate(cases) == []


def test_the_purchasing_decisions_meet_the_release_gate(cases):
    report = golden.evaluate(cases)
    assert report["failures"] == []
    assert report["score"] >= golden.threshold()


def test_every_category_is_represented(cases):
    assert {c["category"] for c in cases} == golden.CATEGORIES


# --- the gate can fail --------------------------------------------------------
# Each test re-introduces a defect into the real shared module (restored by
# monkeypatch) and asserts exactly which golden cases catch it, and why.

def test_the_evaluation_catches_the_double_buy_incident(monkeypatch, cases):
    """Re-introduce the live defect: inbound stock silently read as zero."""
    gov = golden.governance_module()
    original = gov.reorder_plan

    def plan_ignoring_inbound(item):
        saved = gov.incoming_quantity
        gov.incoming_quantity = lambda _item: 0.0
        try:
            return original(item)
        finally:
            gov.incoming_quantity = saved

    monkeypatch.setattr(gov, "reorder_plan", plan_ignoring_inbound)
    report = golden.evaluate(cases)
    failures = {f["id"]: f for f in report["failures"]}
    assert set(failures) == {"RD-004", "RD-005", "RD-014"}
    assert failures["RD-004"]["mismatches"]["suggested_quantity"] == {"want": 0, "got": 73}
    assert report["score"] < golden.threshold()


def test_the_evaluation_catches_an_off_by_one_threshold(monkeypatch, cases):
    gov = golden.governance_module()
    original = gov.reorder_plan

    def reorder_at_the_level(item):
        item = dict(item)
        if item.get("reorder_level") is not None:
            item["reorder_level"] = float(item["reorder_level"]) + 1   # "<=" instead of "<"
        return original(item)

    monkeypatch.setattr(gov, "reorder_plan", reorder_at_the_level)
    assert {f["id"] for f in golden.evaluate(cases)["failures"]} == {"RD-002"}


def test_the_evaluation_catches_a_purchase_order_number_read_as_a_sku(monkeypatch, cases):
    gov = golden.governance_module()
    monkeypatch.setattr(gov, "_NOT_A_SKU", ())
    assert {f["id"] for f in golden.evaluate(cases)["failures"]} == {"SK-004"}


def test_a_crash_is_a_failed_case_not_a_failed_run(monkeypatch, cases):
    gov = golden.governance_module()

    def explode(*_a, **_k):
        raise ValueError("boom")

    monkeypatch.setattr(gov, "reorder_plan", explode)
    monkeypatch.setattr(gov, "sku_from_text", explode)
    report = golden.evaluate(cases)
    assert report["passed"] == 0
    assert all("boom" in f["error"] for f in report["failures"])


# --- golden-set governance (GOV-13) --------------------------------------------

def test_removing_a_case_without_a_retirement_record_is_refused(cases):
    problems = golden.validate([c for c in cases if c["id"] != "RD-004"])
    assert any("RD-004" in p and "retirement" in p for p in problems)


def test_a_retirement_needs_a_reason_and_an_approver(monkeypatch, tmp_path, cases):
    retired = tmp_path / "retired.json"
    retired.write_text('[{"id": "RD-004"}]')
    monkeypatch.setattr(golden, "RETIRED", retired)
    problems = golden.validate([c for c in cases if c["id"] != "RD-004"])
    assert any("reason and an approver" in p for p in problems)


def test_editing_the_dataset_without_updating_the_manifest_is_refused(monkeypatch, cases):
    monkeypatch.setattr(golden, "file_digest", lambda path=golden.GOLDEN: "0" * 64)
    assert any("MANIFEST.json sha256" in p for p in golden.validate(cases))


def test_a_case_without_provenance_is_refused(cases):
    broken = copy.deepcopy(cases)
    broken[0]["rationale"] = ""
    broken[1]["source"] = "made-up"
    problems = golden.validate(broken)
    assert any("rationale" in p for p in problems)
    assert any("source must be" in p for p in problems)


def test_a_new_case_must_be_added_to_the_manifest(cases):
    extra = copy.deepcopy(cases[0])
    extra["id"] = "RD-999"
    assert any("RD-999" in p and "MANIFEST" in p for p in golden.validate(cases + [extra]))


# --- metric 9 -------------------------------------------------------------------

def test_the_evaluation_result_becomes_metric_9(cases):
    report = golden.evaluate(cases)
    assert metrics.compute([], [], report)["m9_quality"]["score"] == report["score"]
