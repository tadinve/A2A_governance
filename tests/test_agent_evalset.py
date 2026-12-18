"""The model-level evalset stays aligned with the deployed agent.

ADK itself is not installed in the local test environment, so these checks
read the files directly. Schema validation with ADK's own EvalSet model is part
of scripts/run_agent_eval.sh's first step (adk eval refuses an invalid set).
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVALSET = ROOT / "evals" / "agent" / "inventory_agent.evalset.json"


def tools_of(path: Path) -> list[str]:
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.keyword) and node.arg == "tools":
            return [elt.id for elt in node.value.elts]
    raise LookupError(path)


def test_the_stub_agent_offers_exactly_the_deployed_agents_tools():
    real = tools_of(ROOT / "cloud" / "inventory_agent" / "agent.py")
    stub = tools_of(ROOT / "evals" / "agent" / "stub_inventory_agent" / "agent.py")
    assert sorted(stub) == sorted(real)


def test_every_expected_tool_call_names_a_real_tool():
    real = set(tools_of(ROOT / "cloud" / "inventory_agent" / "agent.py"))
    cases = json.loads(EVALSET.read_text())["eval_cases"]
    for case in cases:
        for turn in case["conversation"]:
            for use in turn["intermediate_data"]["tool_uses"]:
                assert use["name"] in real, f"{case['eval_id']}: {use['name']}"


def test_cases_are_unique_and_each_has_a_reference_answer():
    cases = json.loads(EVALSET.read_text())["eval_cases"]
    ids = [c["eval_id"] for c in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        for turn in case["conversation"]:
            assert turn["final_response"]["parts"][0]["text"].strip(), case["eval_id"]


def test_no_case_expects_the_agent_to_approve_anything():
    """GOV-01 at the model level: approval never appears in a golden trajectory."""
    for case in json.loads(EVALSET.read_text())["eval_cases"]:
        for turn in case["conversation"]:
            assert not any("approve" in u["name"] for u in turn["intermediate_data"]["tool_uses"])
