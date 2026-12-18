"""Offline evaluation of the purchasing decisions against the golden dataset.

The agents' business decisions -- whether to reorder, how much, and which SKU
a request is about -- are made by deterministic code shared by every agent
package (cloud/*/governance.py). This evaluates that code against
evals/golden/purchasing_decisions.jsonl with no model, no network and no cloud:
it runs on every build and gates releases (Chapter 2 and 3).

The model's own choices (which tool, which arguments) are evaluated separately
with ADK's trajectory evaluation in evals/agent/, against stubbed tools.

Golden-set governance (GOV-13) is enforced by validate(): every case carries
its provenance, ids are unique, and a case id that was ever published can only
disappear by being listed, with a reason and an approver, in
evals/golden/retired.json.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import sys
import types
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = ROOT / "evals" / "golden"
GOLDEN = GOLDEN_DIR / "purchasing_decisions.jsonl"
MANIFEST = GOLDEN_DIR / "MANIFEST.json"
RETIRED = GOLDEN_DIR / "retired.json"
THRESHOLDS = ROOT / "evals" / "thresholds.json"

REQUIRED_FIELDS = {"id", "category", "source", "added", "added_by", "rationale", "input", "expected"}
SOURCES = {"synthetic", "incident", "production-trace"}
CATEGORIES = {"reorder", "unresolved", "sku", "adversarial"}

_PKG = "golden_eval_lib"


def governance_module():
    """The shared governance module, loaded from the inventory agent package
    under a private name (the package uses relative imports)."""
    if _PKG not in sys.modules:
        package = types.ModuleType(_PKG)
        package.__path__ = [str(ROOT / "cloud" / "inventory_agent")]  # type: ignore[attr-defined]
        sys.modules[_PKG] = package
    return importlib.import_module(f"{_PKG}.governance")


def load_cases(path: Path = GOLDEN) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def file_digest(path: Path = GOLDEN) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate(cases: list[dict[str, Any]]) -> list[str]:
    """Return every governance problem with the dataset (empty when sound)."""
    problems = []
    ids = Counter(c.get("id") for c in cases)
    problems += [f"duplicate id {i}" for i, n in ids.items() if n > 1]
    for case in cases:
        missing = REQUIRED_FIELDS - case.keys()
        if missing:
            problems.append(f"{case.get('id')}: missing {sorted(missing)}")
        if case.get("source") not in SOURCES:
            problems.append(f"{case.get('id')}: source must be one of {sorted(SOURCES)}")
        if case.get("category") not in CATEGORIES:
            problems.append(f"{case.get('id')}: category must be one of {sorted(CATEGORIES)}")
        if not str(case.get("rationale", "")).strip():
            problems.append(f"{case.get('id')}: a case without a rationale cannot be reviewed")
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {"case_ids": []}
    retired = {r["id"]: r for r in (json.loads(RETIRED.read_text()) if RETIRED.exists() else [])}
    for r in retired.values():
        if not r.get("reason") or not r.get("approved_by"):
            problems.append(f"{r['id']}: retirement needs a reason and an approver")
    vanished = set(manifest["case_ids"]) - set(ids) - set(retired)
    problems += [f"{i}: removed without a retirement record (evals/golden/retired.json)"
                 for i in sorted(vanished)]
    unlisted = set(ids) - set(manifest["case_ids"])
    problems += [f"{i}: not in MANIFEST.json; add it there in the same change" for i in sorted(unlisted)]
    if manifest.get("sha256") and manifest["sha256"] != file_digest():
        problems.append("purchasing_decisions.jsonl changed but MANIFEST.json sha256 was not "
                        "updated: run scripts/run_offline_eval.py --update-manifest and have the "
                        "change reviewed")
    return problems


@contextmanager
def _world(gov, case_input: dict[str, Any]) -> Iterator[None]:
    """Stand in for Zoho and the policy store for one case, then restore."""
    saved = gov.reorder_policy, gov.incoming_quantity
    incoming = case_input.get("incoming", 0)

    def fake_incoming(item):
        if incoming == "error":
            raise RuntimeError("Zoho unavailable")
        return float(incoming)

    gov.reorder_policy = lambda: case_input.get("policy", {})
    gov.incoming_quantity = fake_incoming
    try:
        yield
    finally:
        gov.reorder_policy, gov.incoming_quantity = saved


def run_case(gov, case: dict[str, Any]) -> dict[str, Any]:
    expected, inp = case["expected"], case["input"]
    try:
        if case["category"] in {"sku", "adversarial"}:
            actual: dict[str, Any] = {"sku": gov.sku_from_text(inp["text"], inp["default"])}
        else:
            with _world(gov, inp):
                actual = gov.reorder_plan(dict(inp["item"]))
    except Exception as exc:  # noqa: BLE001 - a crash is a failed case, not a failed run
        return {"id": case["id"], "passed": False, "error": f"{type(exc).__name__}: {exc}"}
    mismatches = {}
    for key, want in expected.items():
        if key == "reason_contains":
            if want not in str(actual.get("reason", "")):
                mismatches[key] = {"want": want, "got": actual.get("reason")}
        elif actual.get(key) != want:
            mismatches[key] = {"want": want, "got": actual.get(key)}
    return {"id": case["id"], "passed": not mismatches, **({"mismatches": mismatches} if mismatches else {})}


def evaluate(cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cases = load_cases() if cases is None else cases
    gov = governance_module()
    results = [run_case(gov, c) for c in cases]
    by_category: dict[str, list[bool]] = defaultdict(list)
    for case, result in zip(cases, results):
        by_category[case["category"]].append(result["passed"])
    passed = sum(r["passed"] for r in results)
    return {
        "suite": "purchasing_decisions",
        "run_at": datetime.now(timezone.utc).isoformat(),
        "golden_sha256": file_digest(),
        "total": len(results),
        "passed": passed,
        "score": round(passed / len(results), 4) if results else None,
        "by_category": {k: round(sum(v) / len(v), 4) for k, v in sorted(by_category.items())},
        "failures": [r for r in results if not r["passed"]],
    }


def threshold(suite: str = "purchasing_decisions") -> float:
    return float(json.loads(THRESHOLDS.read_text())[suite])
