"""Continuous evaluation: run the suites, compare with the last run, keep the history.

One run produces one *entry*:

* what ran: code commit, golden-dataset hash, model, which fault (if a drill);
* each suite's score, gate and failing case ids;
* the comparison with the previous non-drill run: cases newly failing,
  newly passing, whether the dataset changed;
* a status: ``pass``, ``regression`` (a case that passed last time fails now),
  ``below_gate`` (a suite is under its threshold) or ``error`` (a suite could
  not run at all).

The entry is appended to a history (a local JSONL file, or a JSONL object in
Cloud Storage) and printed as one structured log line, which Cloud Logging
turns into the ``a2a_eval_runs`` metric, the alert, and the BigQuery trend
table. Recording the commit, dataset hash and model on every run is what lets
a score change be attributed: code, data or model.

Suites:

* ``purchasing_decisions`` -- the golden dataset against the real governance
  code. Deterministic, no model, no network. Always runs.
* ``agent_trajectory`` -- the ADK evalset against the real agent instructions
  on a real model (Vertex AI). Opt in with ``include_agent``; costs model calls.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import eval_faults, golden

ROOT = golden.ROOT
AGENT_EVAL_DIR = ROOT / "evals" / "agent"
AGENT_APP = "stub_inventory_agent"
STATUSES = ("pass", "regression", "below_gate", "error")


# --- suites ------------------------------------------------------------------

def gate(suite: str) -> float:
    return float(json.loads(golden.THRESHOLDS.read_text())[suite])


def purchasing_suite(fault: str | None = None) -> dict[str, Any]:
    cases = golden.load_cases()
    problems = golden.validate(cases)
    if problems:
        return {"error": "golden dataset is not sound: " + "; ".join(problems[:5])}
    with eval_faults.injected(fault):
        report = golden.evaluate(cases)
    return {
        "score": report["score"], "passed": report["passed"], "total": report["total"],
        "gate": gate("purchasing_decisions"),
        "case_ids": sorted(c["id"] for c in cases),
        "failed_ids": sorted(f["id"] for f in report["failures"]),
        "by_category": report["by_category"],
    }


def _g(d: Any, *keys: str) -> Any:
    """First present key, snake_case or camelCase (ADK has written both)."""
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d:
            return d[k]
    return None


def _tool_calls(invocation: Any) -> list[str]:
    data = _g(invocation, "intermediate_data", "intermediateData") or {}
    calls = list(_g(data, "tool_uses", "toolUses") or [])
    for event in _g(data, "invocation_events", "invocationEvents") or []:
        for part in (_g(_g(event, "content") or {}, "parts") or []):
            if _g(part, "function_call", "functionCall"):
                calls.append(_g(part, "function_call", "functionCall"))
    return [f"{_g(c, 'name')}({json.dumps(_g(c, 'args') or {}, sort_keys=True)})" for c in calls]


def _text(invocation: Any) -> str:
    content = _g(invocation, "final_response", "finalResponse") or {}
    return " ".join(str(_g(p, "text") or "") for p in (_g(content, "parts") or [])).strip()


def _why_failed(case: dict[str, Any]) -> dict[str, Any]:
    """What a failing case did, so a cloud run below the gate explains itself:
    each metric's score against its threshold, the tool calls the model made
    against the expected ones, and the start of its reply."""
    out: dict[str, Any] = {"metrics": {}}
    for m in _g(case, "overall_eval_metric_results", "overallEvalMetricResults") or []:
        out["metrics"][_g(m, "metric_name", "metricName")] = {
            "score": _g(m, "score"), "threshold": _g(m, "threshold"),
            "passed": _g(m, "eval_status", "evalStatus") in (1, "PASSED", "EvalStatus.PASSED")}
    per_inv = _g(case, "eval_metric_result_per_invocation", "evalMetricResultPerInvocation") or []
    if per_inv:
        last = per_inv[-1]
        actual = _g(last, "actual_invocation", "actualInvocation") or {}
        expected = _g(last, "expected_invocation", "expectedInvocation") or {}
        out["tool_calls"] = _tool_calls(actual)
        out["expected_tool_calls"] = _tool_calls(expected)
        out["response"] = _text(actual)[:300]
    return out


def parse_adk_result(data: dict[str, Any] | str) -> dict[str, Any]:
    """Summarise an ADK EvalSetResult (as saved under .adk/eval_history)."""
    if isinstance(data, str):          # older ADK versions double-encoded the JSON
        data = json.loads(data)
    cases = data.get("eval_case_results", data.get("evalCaseResults", []))
    ids, failed = [], []
    why: dict[str, dict[str, Any]] = {}
    for case in cases:
        case_id = case.get("eval_id", case.get("evalId", ""))
        status = case.get("final_eval_status", case.get("finalEvalStatus"))
        ids.append(case_id)
        if status not in (1, "PASSED", "EvalStatus.PASSED"):
            failed.append(case_id)
            try:
                why[case_id] = _why_failed(case)
            except Exception as exc:      # explaining must never break the summary
                why[case_id] = {"unreadable": f"{type(exc).__name__}: {exc}"}
    total = len(ids)
    return {
        "failures": why,
        "score": round((total - len(failed)) / total, 4) if total else None,
        "passed": total - len(failed), "total": total,
        "case_ids": sorted(ids), "failed_ids": sorted(failed),
    }


def agent_suite(adk: str = "adk", timeout: int = 1500) -> dict[str, Any]:
    """Run `adk eval` on the stub agent and read the result file it writes."""
    history_dir = AGENT_EVAL_DIR / AGENT_APP / ".adk" / "eval_history"
    started = time.time()
    try:
        proc = subprocess.run(
            [adk, "eval", AGENT_APP, "inventory_agent.evalset.json",
             "--config_file_path", "test_config.json"],
            cwd=AGENT_EVAL_DIR, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": f"adk eval did not run: {type(exc).__name__}: {exc}"}
    fresh = sorted((p for p in history_dir.glob("*.json") if p.stat().st_mtime >= started - 1),
                   key=lambda p: p.stat().st_mtime)
    if not fresh:
        tail = (proc.stderr or proc.stdout or "")[-400:]
        return {"error": f"adk eval wrote no result (exit {proc.returncode}): {tail}"}
    summary = parse_adk_result(json.loads(fresh[-1].read_text()))
    if summary["total"] == 0:
        return {"error": "adk eval result has no cases"}
    summary["gate"] = gate("agent_trajectory")
    summary["model"] = os.getenv("MODEL", "gemini-2.5-flash")
    summary["criteria"] = criteria()
    return summary


def criteria() -> dict[str, Any]:
    """The per-case criteria the run was scored with, including the judge model:
    a score is only comparable with another scored by the same yardstick."""
    try:
        return json.loads((AGENT_EVAL_DIR / "test_config.json").read_text()).get("criteria", {})
    except (OSError, ValueError):
        return {}


# --- comparison and status ---------------------------------------------------

def baseline(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The last run that was not a drill: a drill must not become the baseline,
    or a real regression of the same cases the next night would look unchanged."""
    for entry in reversed(history):
        if not entry.get("injected_fault"):
            return entry
    return None


def suite_baselines(history: list[dict[str, Any]]) -> dict[str, Any]:
    """Per suite, the last non-drill run in which that suite actually ran.

    A run where a suite errored is no baseline for it: comparing against an
    error compares nothing, so the next night's regression would go unflagged.
    Returns the same shape as a history entry, for ``compare``, plus the run
    each suite's baseline came from."""
    suites: dict[str, dict[str, Any]] = {}
    run_ids: dict[str, str] = {}
    for entry in reversed(history):
        if entry.get("injected_fault"):
            continue
        for name, result in (entry.get("suites") or {}).items():
            if name not in suites and "error" not in result:
                suites[name] = result
                run_ids[name] = entry.get("run_id")
    return {"suites": suites, "run_ids": run_ids}


def compare(previous: dict[str, Any] | None, suites: dict[str, dict[str, Any]]) -> dict[str, Any]:
    newly_failing: dict[str, list[str]] = {}
    newly_passing: dict[str, list[str]] = {}
    for name, now in suites.items():
        before = (previous or {}).get("suites", {}).get(name)
        if not before or "error" in now or "error" in before:
            continue
        known = set(before.get("case_ids", []))
        was_failing, is_failing = set(before.get("failed_ids", [])), set(now.get("failed_ids", []))
        # Only cases that existed and passed last time count as regressions;
        # a newly added case that fails is reported by the gate, not here.
        worse = sorted((is_failing - was_failing) & known)
        better = sorted(was_failing - is_failing)
        if worse:
            newly_failing[name] = worse
        if better:
            newly_passing[name] = better
    return {"newly_failing": newly_failing, "newly_passing": newly_passing}


def status_of(suites: dict[str, dict[str, Any]], comparison: dict[str, Any]) -> str:
    if any("error" in s for s in suites.values()):
        return "error"
    if comparison["newly_failing"]:
        return "regression"
    if any(s["score"] is None or s["score"] < s["gate"] for s in suites.values()):
        return "below_gate"
    return "pass"


def git_sha() -> str:
    if os.getenv("GIT_SHA"):
        return os.environ["GIT_SHA"]
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10).stdout.strip() or "unknown"
    except OSError:
        return "unknown"


def run(history: list[dict[str, Any]], *, fault: str | None = None, include_agent: bool = False,
        agent_runner: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    suites = {"purchasing_decisions": purchasing_suite(fault)}
    if include_agent:
        suites["agent_trajectory"] = (agent_runner or agent_suite)()
    previous = baseline(history)
    per_suite = suite_baselines(history)
    comparison = compare(per_suite, suites)
    dataset = golden.file_digest()
    entry = {
        "run_id": f"eval-{started.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}",
        "started_at": started.isoformat(),
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "git_sha": git_sha(),
        "golden_sha256": dataset,
        "model": os.getenv("MODEL", "gemini-2.5-flash") if include_agent else None,
        "execution": os.getenv("CLOUD_RUN_EXECUTION", "local"),
        "injected_fault": fault or None,
        "suites": suites,
        "previous_run_id": previous["run_id"] if previous else None,
        "baseline_run_ids": per_suite["run_ids"],
        "dataset_changed": bool(previous) and previous.get("golden_sha256") != dataset,
        # A suite scored with different criteria (thresholds, judge model) than
        # its baseline: its score moved because the yardstick moved.
        "criteria_changed": sorted(
            name for name, now in suites.items()
            if "criteria" in now and name in per_suite["suites"]
            and per_suite["suites"][name].get("criteria") != now["criteria"]),
        **comparison,
    }
    entry["status"] = status_of(suites, comparison)
    return entry


def log_line(entry: dict[str, Any]) -> str:
    """One Cloud Logging structured line: severity drives the alert."""
    severity = "INFO" if entry["status"] == "pass" else "ERROR"
    if entry["status"] == "pass" and (entry.get("dataset_changed") or entry.get("criteria_changed")):
        severity = "WARNING"   # scores moved because the yardstick moved: review it
    return json.dumps({"severity": severity, "message": "EVAL_RUN", "eval_run": entry},
                      sort_keys=True)


# --- history stores ----------------------------------------------------------

class LocalHistory:
    def __init__(self, path: Path):
        self.path = Path(path)

    def read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def append(self, entry: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")


class GcsHistory:
    """A JSONL object in Cloud Storage. Appends are read-modify-write guarded by
    the object generation, so two overlapping runs cannot drop each other's entry."""

    def __init__(self, uri: str, client: Any = None):
        if not uri.startswith("gs://") or "/" not in uri[5:]:
            raise ValueError("history URI must look like gs://bucket/path.jsonl")
        bucket, _, name = uri[5:].partition("/")
        if client is None:
            from google.cloud import storage  # only needed in the cloud
            client = storage.Client()
        self.blob = client.bucket(bucket).blob(name)

    def _load(self) -> tuple[str, int]:
        if not self.blob.exists():
            return "", 0
        self.blob.reload()
        return self.blob.download_as_text(), int(self.blob.generation)

    def read(self) -> list[dict[str, Any]]:
        text, _ = self._load()
        return [json.loads(line) for line in text.splitlines() if line.strip()]

    def append(self, entry: dict[str, Any], attempts: int = 5) -> None:
        for _ in range(attempts):
            text, generation = self._load()
            try:
                self.blob.upload_from_string(text + json.dumps(entry, sort_keys=True) + "\n",
                                             content_type="application/x-ndjson",
                                             if_generation_match=generation)
                return
            except Exception as exc:  # noqa: BLE001 - only a precondition race is retried
                if "412" not in str(exc) and "Precondition" not in type(exc).__name__:
                    raise
        raise RuntimeError("could not append to the evaluation history after concurrent writes")


def history_store(location: str) -> LocalHistory | GcsHistory:
    return GcsHistory(location) if location.startswith("gs://") else LocalHistory(Path(location))
