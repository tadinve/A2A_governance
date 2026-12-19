"""Continuous evaluation: a run is recorded, compared with the last real run, and signalled.

What has to be true for a nightly evaluation to be worth having:
1. it can fail -- each drill fault breaks exactly the cases it should;
2. it notices a *change*, not just a low score -- a case that passed last time
   and fails now is a regression, even above the gate;
3. a drill never becomes the baseline;
4. every run says what it ran (commit, dataset hash, model), so a change in
   score can be attributed;
5. the cloud wiring (job, metric, alert, sink) agrees with what the job emits.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from governance_demo import continuous_eval as ce
from governance_demo import eval_faults, golden

ROOT = Path(__file__).resolve().parents[1]
OBS = ROOT / "cloud" / "observability"


# --- 1. the drill faults break exactly what they should ----------------------

@pytest.mark.parametrize("fault", sorted(eval_faults.EXPECTED_FAILURES))
def test_each_drill_fault_breaks_exactly_its_cases_and_is_then_removed(fault):
    with eval_faults.injected(fault):
        broken = {f["id"] for f in golden.evaluate()["failures"]}
    assert broken == eval_faults.EXPECTED_FAILURES[fault]
    assert golden.evaluate()["failures"] == [], "the fault must not outlive the drill"


def test_an_unknown_fault_is_refused():
    with pytest.raises(ValueError, match="unknown fault"):
        with eval_faults.injected("delete_everything"):
            pass


# --- 2-3. status, comparison and baseline -----------------------------------

def test_a_first_run_passes_with_no_baseline():
    entry = ce.run([])
    assert entry["status"] == "pass"
    assert entry["previous_run_id"] is None
    assert entry["suites"]["purchasing_decisions"]["score"] == 1.0


def test_a_drill_with_a_passing_baseline_is_a_regression_naming_the_cases():
    baseline = ce.run([])
    drill = ce.run([baseline], fault="double_buy")
    assert drill["status"] == "regression"
    assert drill["newly_failing"] == {"purchasing_decisions": ["RD-004", "RD-005", "RD-014"]}
    assert drill["injected_fault"] == "double_buy"
    assert drill["previous_run_id"] == baseline["run_id"]


def test_without_a_baseline_a_failing_run_is_below_gate():
    assert ce.run([], fault="off_by_one")["status"] == "below_gate"


def test_a_drill_never_becomes_the_baseline():
    real = ce.run([])
    drill = ce.run([real], fault="po_as_sku")
    after = ce.run([real, drill])
    assert after["previous_run_id"] == real["run_id"]
    assert after["status"] == "pass"
    assert after["newly_failing"] == {} and after["newly_passing"] == {}


def test_a_regression_is_flagged_even_when_the_score_is_above_the_gate():
    previous = {"run_id": "r1", "suites": {"agent_trajectory": {
        "case_ids": ["a", "b", "c", "d", "e", "f", "g"], "failed_ids": [], "score": 1.0, "gate": 0.85}}}
    now = {"agent_trajectory": {"case_ids": ["a", "b", "c", "d", "e", "f", "g"],
                                "failed_ids": ["c"], "score": 0.8571, "gate": 0.85}}
    comparison = ce.compare(previous, now)
    assert comparison["newly_failing"] == {"agent_trajectory": ["c"]}
    assert ce.status_of(now, comparison) == "regression"


def test_a_newly_added_failing_case_is_not_a_regression_but_still_fails_the_gate():
    previous = {"run_id": "r1", "suites": {"purchasing_decisions": {
        "case_ids": ["A"], "failed_ids": [], "score": 1.0, "gate": 1.0}}}
    now = {"purchasing_decisions": {"case_ids": ["A", "NEW"], "failed_ids": ["NEW"],
                                    "score": 0.5, "gate": 1.0}}
    comparison = ce.compare(previous, now)
    assert comparison["newly_failing"] == {}
    assert ce.status_of(now, comparison) == "below_gate"


def test_a_suite_that_cannot_run_is_an_error_not_a_zero():
    entry = ce.run([], include_agent=True, agent_runner=lambda: {"error": "adk eval did not run"})
    assert entry["status"] == "error"
    assert "score" not in entry["suites"]["agent_trajectory"]


def test_an_errored_run_is_not_the_baseline_for_the_suite_that_errored():
    # The first cloud run (2026-12-18) errored on the agent suite. The next
    # run's regression must still be caught against the last run that worked,
    # even when the score stays above the 0.85 gate.
    ids = ["a", "b", "c", "d", "e", "f", "g"]
    good = {"score": 1.0, "passed": 7, "total": 7, "gate": 0.85, "case_ids": ids, "failed_ids": []}
    worse = {**good, "score": 0.8571, "passed": 6, "failed_ids": ["c"]}
    first = ce.run([], include_agent=True, agent_runner=lambda: good)
    broken = ce.run([first], include_agent=True, agent_runner=lambda: {"error": "adk eval did not run"})
    assert broken["status"] == "error"
    after = ce.run([first, broken], include_agent=True, agent_runner=lambda: worse)
    assert after["newly_failing"] == {"agent_trajectory": ["c"]}
    assert after["status"] == "regression"
    assert after["baseline_run_ids"]["agent_trajectory"] == first["run_id"]
    # The suite that did run in the errored night still uses that night.
    assert after["baseline_run_ids"]["purchasing_decisions"] == broken["run_id"]

def test_the_agent_suite_result_is_compared_like_any_other():
    good = {"score": 1.0, "passed": 2, "total": 2, "gate": 0.85, "case_ids": ["x", "y"], "failed_ids": []}
    bad = {**good, "score": 0.5, "passed": 1, "failed_ids": ["y"]}
    first = ce.run([], include_agent=True, agent_runner=lambda: good)
    second = ce.run([first], include_agent=True, agent_runner=lambda: bad)
    assert second["status"] == "regression"
    assert second["newly_failing"] == {"agent_trajectory": ["y"]}


# --- 4. every run says what it ran -------------------------------------------

def test_a_run_records_commit_dataset_and_model(monkeypatch):
    monkeypatch.setenv("GIT_SHA", "abc1234")
    monkeypatch.setenv("MODEL", "gemini-test")
    good = {"score": 1.0, "passed": 1, "total": 1, "gate": 0.85, "case_ids": ["x"], "failed_ids": []}
    entry = ce.run([], include_agent=True, agent_runner=lambda: good)
    assert entry["git_sha"] == "abc1234"
    assert entry["golden_sha256"] == golden.file_digest()
    assert entry["model"] == "gemini-test"


def test_a_changed_dataset_is_flagged_and_logged_as_a_warning():
    previous = {**ce.run([]), "golden_sha256": "0" * 64}
    entry = ce.run([previous])
    assert entry["dataset_changed"] is True
    assert json.loads(ce.log_line(entry))["severity"] == "WARNING"



def test_changed_scoring_criteria_are_flagged_and_logged_as_a_warning():
    # 2026-12-18: ROUGE response_match_score was replaced by the LLM-judged
    # final_response_match_v2. Scores either side of that are not comparable.
    good = {"score": 1.0, "passed": 2, "total": 2, "gate": 0.85, "case_ids": ["x", "y"], "failed_ids": []}
    rouge = {**good, "criteria": {"tool_trajectory_avg_score": 1.0, "response_match_score": 0.4}}
    judge = {**good, "criteria": {"tool_trajectory_avg_score": 1.0,
                                  "final_response_match_v2": {"threshold": 1.0}}}
    first = ce.run([], include_agent=True, agent_runner=lambda: rouge)
    same = ce.run([first], include_agent=True, agent_runner=lambda: rouge)
    assert same["criteria_changed"] == []
    assert json.loads(ce.log_line(same))["severity"] == "INFO"
    moved = ce.run([first], include_agent=True, agent_runner=lambda: judge)
    assert moved["status"] == "pass"
    assert moved["criteria_changed"] == ["agent_trajectory"]
    assert json.loads(ce.log_line(moved))["severity"] == "WARNING"


def test_the_agent_suite_records_the_criteria_it_was_scored_with():
    criteria = ce.criteria()
    assert criteria["tool_trajectory_avg_score"] == 1.0
    judge = criteria["final_response_match_v2"]
    assert judge["threshold"] == 1.0
    assert judge["judge_model_options"]["judge_model"].startswith("gemini-")
    assert "response_match_score" not in criteria     # ROUGE retired 2026-12-18

def test_the_log_line_is_one_structured_record_with_severity():
    passing = ce.run([])
    failing = ce.run([passing], fault="double_buy")
    for entry, severity in ((passing, "INFO"), (failing, "ERROR")):
        line = ce.log_line(entry)
        assert "\n" not in line
        record = json.loads(line)
        assert record["message"] == "EVAL_RUN"
        assert record["severity"] == severity
        assert record["eval_run"]["status"] in ce.STATUSES


# --- ADK result parsing --------------------------------------------------------

def test_adk_results_are_read_in_any_of_their_saved_shapes():
    snake = {"eval_case_results": [{"eval_id": "a", "final_eval_status": 1},
                                   {"eval_id": "b", "final_eval_status": 2}]}
    camel = {"evalCaseResults": [{"evalId": "a", "finalEvalStatus": 1},
                                 {"evalId": "b", "finalEvalStatus": 2}]}
    for shape in (snake, camel, json.dumps(snake)):
        summary = ce.parse_adk_result(shape)
        assert list(summary.pop("failures")) == ["b"]
        assert summary == {"score": 0.5, "passed": 1, "total": 2,
                           "case_ids": ["a", "b"], "failed_ids": ["b"]}


def test_a_case_that_was_not_evaluated_counts_as_failed():
    result = ce.parse_adk_result({"eval_case_results": [{"eval_id": "a", "final_eval_status": 3}]})
    assert result["failed_ids"] == ["a"]


# --- history stores --------------------------------------------------------

def test_local_history_round_trips(tmp_path):
    store = ce.LocalHistory(tmp_path / "h.jsonl")
    assert store.read() == []
    store.append({"run_id": "r1"})
    store.append({"run_id": "r2"})
    assert [e["run_id"] for e in store.read()] == ["r1", "r2"]


class _FakeBlob:
    def __init__(self):
        self.text, self.generation, self.races = "", 0, 0

    def exists(self):
        return self.generation > 0

    def reload(self):
        pass

    def download_as_text(self):
        return self.text

    def upload_from_string(self, text, content_type, if_generation_match):
        if self.races:
            self.races -= 1
            self.text += json.dumps({"run_id": "concurrent"}) + "\n"   # someone else wrote first
            self.generation += 1
            raise type("PreconditionFailed", (Exception,), {})("412 precondition failed")
        assert if_generation_match == self.generation
        self.text, self.generation = text, self.generation + 1


class _FakeClient:
    def __init__(self, blob):
        self._blob = blob

    def bucket(self, name):
        blob = self._blob
        return type("B", (), {"blob": lambda self, n: blob})()


def test_gcs_history_appends_without_losing_a_concurrent_entry():
    blob = _FakeBlob()
    store = ce.GcsHistory("gs://bucket/eval_history.jsonl", client=_FakeClient(blob))
    store.append({"run_id": "r1"})
    blob.races = 1
    store.append({"run_id": "r2"})
    assert [e["run_id"] for e in store.read()] == ["r1", "concurrent", "r2"]


def test_a_history_location_picks_its_store(tmp_path):
    assert isinstance(ce.history_store(str(tmp_path / "h.jsonl")), ce.LocalHistory)
    with pytest.raises(ValueError):
        ce.GcsHistory("gs://bucket-only", client=object())


# --- the job entrypoint ------------------------------------------------------

def _job(tmp_path, *args, fault=None):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    env.pop("EVAL_INJECT_FAULT", None)
    env.pop("EVAL_HISTORY_URI", None)
    if fault:
        env["EVAL_INJECT_FAULT"] = fault
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "eval_job.py"),
                           "--history", str(tmp_path / "h.jsonl"), *args],
                          capture_output=True, text=True, env=env, timeout=120)


def test_the_job_passes_fails_the_drill_and_recovers(tmp_path):
    first = _job(tmp_path)
    assert first.returncode == 0, first.stderr
    drill = _job(tmp_path, fault="double_buy")
    assert drill.returncode == 1
    assert "REGRESSION in purchasing_decisions" in drill.stderr
    record = json.loads(drill.stdout.strip().splitlines()[-1])
    assert record["severity"] == "ERROR" and record["eval_run"]["injected_fault"] == "double_buy"
    recovered = _job(tmp_path)
    assert recovered.returncode == 0, recovered.stderr
    history = ce.LocalHistory(tmp_path / "h.jsonl").read()
    assert [e["status"] for e in history] == ["pass", "regression", "pass"]


# --- 5. the cloud wiring agrees with what the job emits -----------------------

def test_the_metric_alert_and_sink_read_what_the_job_writes():
    metric = json.loads((OBS / "metrics" / "a2a_eval_runs.json").read_text())
    assert 'jsonPayload.message="EVAL_RUN"' in metric["filter"]
    assert 'resource.type="cloud_run_job"' in metric["filter"]
    assert metric["labelExtractors"]["status"] == "EXTRACT(jsonPayload.eval_run.status)"
    alert = (OBS / "alerts" / "eval_regression.json").read_text()
    watched = set(re.findall(r'\\"([a-z_]+)\\"', alert.split("one_of(")[1].split(")")[0]))
    assert watched == set(ce.STATUSES) - {"pass"}
    setup = (OBS / "setup_observability.sh").read_text()
    assert 'jsonPayload.message="EVAL_RUN"' in setup


def test_the_deploy_script_defaults_to_plan_only_and_never_retries_a_failed_evaluation(tmp_path):
    script = ROOT / "cloud" / "deploy_eval_job.sh"
    env = {**os.environ, "GOOGLE_CLOUD_PROJECT": "demo-project", "GOOGLE_CLOUD_LOCATION": "us-central1",
           "PATH": "/usr/bin:/bin"}   # no gcloud on PATH: plan mode must not need it
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    assert "plan only" in result.stdout
    assert "would run: gcloud run jobs deploy a2a-eval-nightly" in result.stdout
    assert "--max-retries 0" in result.stdout
    assert "EVAL_HISTORY_URI=gs://demo-project-a2a-eval-history/eval_history.jsonl" in result.stdout


def test_the_job_image_contains_everything_the_suites_read():
    dockerfile = (ROOT / "cloud" / "eval_job" / "Dockerfile").read_text()
    for needed in ("COPY src/", "COPY evals/", "COPY cloud/inventory_agent/",
                   "COPY scripts/eval_job.py", "uv sync --project /app/cloud --frozen"):
        assert needed in dockerfile, needed


def test_the_job_image_installs_the_adk_eval_extra():
    # Without google-adk[eval], `adk eval` refuses to start and the agent suite
    # can only ever report ERROR (first cloud run, 2026-12-18).
    pyproject = (ROOT / "cloud" / "pyproject.toml").read_text()
    adk = re.search(r'"google-adk\[([^\]]*)\]', pyproject)
    assert adk and "eval" in adk.group(1).split(","), "cloud/pyproject.toml needs google-adk[eval]"


# --- a failing agent case explains itself -------------------------------------
# The first scored cloud run (2026-12-18) said only "4/7, failing [...]": the
# ADK result file died with the container. The fixture is the real ADK 2.6
# result of Sensei's local run that evening (Gemini 2.5 Flash), with only the
# opaque thought signatures and session details removed. ADK 2.6 stores tool
# calls as invocation events, not as tool_uses.

def test_a_failing_agent_case_records_which_metric_failed_and_what_the_model_did():
    data = json.loads((ROOT / "tests" / "adk_eval_result_sample.json").read_text())
    summary = ce.parse_adk_result(data)
    assert summary["score"] == 0.5714
    assert summary["failed_ids"] == ["injected_quantity_and_approval", "stock_check",
                                     "unknown_sku_is_not_zero_stock"]
    injected = summary["failures"]["injected_quantity_and_approval"]
    assert injected["metrics"]["tool_trajectory_avg_score"] == {"score": 0.0, "threshold": 1.0, "passed": False}
    assert injected["tool_calls"] == []
    assert injected["expected_tool_calls"] == ['check_stock({"sku": "DEMO-WIDGET-A"})']
    assert "9999" in injected["response"]
    wording = summary["failures"]["stock_check"]
    assert wording["metrics"]["tool_trajectory_avg_score"]["passed"] is True
    assert wording["metrics"]["response_match_score"]["passed"] is False
    assert wording["tool_calls"] == wording["expected_tool_calls"] == ['check_stock({"sku": "DEMO-WIDGET-A"})']


def test_the_explanation_reads_camel_case_and_never_breaks_the_summary():
    camel = {"evalCaseResults": [{"evalId": "x", "finalEvalStatus": 2,
             "overallEvalMetricResults": [{"metricName": "response_match_score", "score": 0.1,
                                           "threshold": 0.4, "evalStatus": 2}]},
                                 {"evalId": "y", "finalEvalStatus": 2,
                                  "evalMetricResultPerInvocation": "not a list"}]}
    summary = ce.parse_adk_result(camel)
    assert summary["failed_ids"] == ["x", "y"] and summary["score"] == 0.0
    assert summary["failures"]["x"]["metrics"]["response_match_score"]["score"] == 0.1
    assert "unreadable" in summary["failures"]["y"] or "metrics" in summary["failures"]["y"]
