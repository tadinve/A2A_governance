"""Run the offline golden-dataset evaluation and gate on its threshold.

    uv run python scripts/run_offline_eval.py                    # evaluate, exit 1 below threshold
    uv run python scripts/run_offline_eval.py --update-manifest  # after a reviewed golden-set change

Writes evidence/eval_results.json, which the metrics report reads as metric 9.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from governance_demo import golden  # noqa: E402


def main() -> int:
    cases = golden.load_cases()
    if "--update-manifest" in sys.argv:
        golden.MANIFEST.write_text(json.dumps({
            "suite": "purchasing_decisions",
            "sha256": golden.file_digest(),
            "case_ids": sorted({c["id"] for c in cases} |
                               set(json.loads(golden.MANIFEST.read_text())["case_ids"]
                                   if golden.MANIFEST.exists() else [])),
            "note": "case_ids only grows; a removed case must be listed in retired.json",
        }, indent=2) + "\n")
        print(f"Updated {golden.MANIFEST.relative_to(ROOT)}")

    problems = golden.validate(cases)
    if problems:
        print("Golden dataset is not sound:")
        for p in problems:
            print(f"  - {p}")
        return 2

    report = golden.evaluate(cases)
    out = ROOT / "evidence" / "eval_results.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    gate = golden.threshold()
    print(f"purchasing_decisions: {report['passed']}/{report['total']} passed, "
          f"score {report['score']} (gate {gate})")
    for cat, score in report["by_category"].items():
        print(f"  {cat:12} {score}")
    for failure in report["failures"]:
        print(f"  FAIL {failure['id']}: {failure.get('mismatches') or failure.get('error')}")
    print(f"Wrote {out.relative_to(ROOT)}")
    return 0 if report["score"] is not None and report["score"] >= gate else 1


if __name__ == "__main__":
    raise SystemExit(main())
