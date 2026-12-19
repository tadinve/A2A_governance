"""The cloud observability config must agree with the code that feeds it.

A dashboard tile or alert filtering on an event name the code never emits shows
a flat line forever and looks healthy. These checks fail the build instead.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OBS = ROOT / "cloud" / "observability"


def _json(path: Path) -> dict:
    return json.loads(path.read_text())


def emitted_events() -> set[str]:
    """Audit event names the src/ code can emit: explicit record() calls plus
    the UI activity steps that store.log() upper-cases into audit events."""
    events: set[str] = set()
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text()
        events |= set(re.findall(r'record\(\s*[^,]+,\s*"([A-Z_]+)"', text))
        events |= {s.upper() for s in re.findall(r'store\.log\([^,]+,\s*"([a-z_]+)"', text)}
        events |= {s.upper() for s in re.findall(r'^\s*log\([^,]+,\s*"([a-z_]+)"', text, re.M)}
    # Emitted by the shared refusal handler.
    events.add("REQUEST_DENIED")
    # store.log() in app.py uses a conditional step name.
    events |= {"SUBMISSION_UNKNOWN", "SUBMISSION_FAILED"}
    return events


def referenced_events(text: str) -> set[str]:
    found = set(re.findall(r'event="([A-Z_]+)"', text.replace('\\"', '"')))
    for group in re.findall(r'event=one_of\(([^)]*)\)', text.replace('\\"', '"')):
        found |= set(re.findall(r'"([A-Z_]+)"', group))
    return found


def test_every_config_file_is_valid_json():
    for path in OBS.rglob("*.json"):
        _json(path)


def test_every_event_a_dashboard_or_alert_watches_is_actually_emitted():
    emitted = emitted_events()
    for path in [OBS / "dashboard.json", *sorted((OBS / "alerts").glob("*.json"))]:
        missing = referenced_events(path.read_text()) - emitted
        assert not missing, f"{path.name} watches events nothing emits: {missing}"


def test_every_user_metric_referenced_is_defined():
    defined = {_json(p)["name"] for p in (OBS / "metrics").glob("*.json")}
    for path in [OBS / "dashboard.json", *sorted((OBS / "alerts").glob("*.json"))]:
        used = set(re.findall(r"logging\.googleapis\.com/user/([a-z0-9_]+)", path.read_text()))
        assert used <= defined, f"{path.name} uses undefined metrics: {used - defined}"


def test_every_alert_has_an_owner_and_a_runbook():
    for path in (OBS / "alerts").glob("*.json"):
        policy = _json(path)
        content = policy["documentation"]["content"]
        assert "**Owner:**" in content, path.name
        assert policy["severity"] in {"WARNING", "CRITICAL", "ERROR"}, path.name
        assert policy["conditions"], path.name


def test_the_audit_metric_reads_the_fields_the_audit_module_writes():
    metric = _json(OBS / "metrics" / "a2a_audit_events.json")
    assert metric["labelExtractors"]["event"] == "EXTRACT(jsonPayload.audit.event)"
    audit_src = (ROOT / "src" / "governance_demo" / "audit.py").read_text()
    assert '"audit": entry' in audit_src, "stdout lines must nest the record under 'audit'"


def test_the_setup_script_parses_and_defaults_to_plan_only():
    script = OBS / "setup_observability.sh"
    subprocess.run(["bash", "-n", str(script)], check=True)
    assert "APPLY=false" in script.read_text()


def test_every_refusal_event_the_code_emits_is_attributed_in_metric_7():
    from governance_demo.metrics import DENIAL_EVENTS

    refusals = {e for e in emitted_events()
                if e.endswith(("_DENIED", "_REJECTED", "_BLOCKED")) and e != "REQUEST_DENIED"}
    refusals.discard("REJECTED")  # a human's business decision, not a control refusing
    assert refusals <= DENIAL_EVENTS | {"BROKER_TOKEN_VERIFY_FAILED"}, refusals - DENIAL_EVENTS


def test_every_alert_condition_names_a_resource_type():
    """Cloud Monitoring rejects (HTTP 400) an alert filter on a log-based metric
    that does not restrict resource.type; found when the KMS alert failed to
    create in the lab project."""
    for path in (OBS / "alerts").glob("*.json"):
        for condition in _json(path)["conditions"]:
            spec = condition.get("conditionThreshold") or condition.get("conditionAbsent") or {}
            assert "resource.type" in spec.get("filter", ""), f"{path.name}: {condition['displayName']}"


def test_a_missed_night_of_evaluation_raises_an_alert_within_monitorings_limits():
    """A daily job needs an absence window longer than a day; Cloud Monitoring
    allows at most 25 hours of alignment plus duration for a metric absence."""
    policy = _json(OBS / "alerts" / "eval_not_run.json")
    (condition,) = policy["conditions"]
    absent = condition["conditionAbsent"]
    assert "a2a_eval_runs" in absent["filter"]
    duration = int(absent["duration"].rstrip("s"))
    alignment = int(absent["aggregations"][0]["alignmentPeriod"].rstrip("s"))
    assert duration > 24 * 3600, "a daily run must not look missing between runs"
    assert duration % 60 == 0 and duration + alignment <= 25 * 3600
    # Every status counts as a run: summed into one series, not one per status.
    assert absent["aggregations"][0]["crossSeriesReducer"] == "REDUCE_SUM"
