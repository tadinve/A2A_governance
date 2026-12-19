"""The scheduled evaluation job: run the suites, record the run, signal the result.

    uv run python scripts/eval_job.py                                # local, history in evidence/
    EVAL_INJECT_FAULT=double_buy uv run python scripts/eval_job.py   # the drill: watch it fail
    uv run python scripts/eval_job.py --agent                        # also the model suite (Vertex AI)

In the cloud this is the entrypoint of the Cloud Run Job `a2a-eval-nightly`
(cloud/deploy_eval_job.sh), started by Cloud Scheduler. Configuration there
comes from the environment:

    EVAL_HISTORY_URI    gs://bucket/eval_history.jsonl (default: evidence/eval_history.jsonl)
    EVAL_INCLUDE_AGENT  1 to run the agent trajectory suite
    EVAL_INJECT_FAULT   double_buy | off_by_one | po_as_sku  (drills only)
    MODEL               model for the agent suite
    ADK                 path to the adk CLI (default: adk on PATH)

Prints one structured log line (message EVAL_RUN) and exits 1 unless the run
passed, so a failed evaluation is also a failed job execution.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from governance_demo import continuous_eval  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", default=os.getenv("EVAL_HISTORY_URI", str(ROOT / "evidence" / "eval_history.jsonl")))
    parser.add_argument("--agent", action="store_true", default=os.getenv("EVAL_INCLUDE_AGENT", "") in {"1", "true", "yes"})
    parser.add_argument("--fault", default=os.getenv("EVAL_INJECT_FAULT", "") or None)
    args = parser.parse_args(argv)

    store = continuous_eval.history_store(args.history)
    adk = os.getenv("ADK", "adk")
    entry = continuous_eval.run(store.read(), fault=args.fault, include_agent=args.agent,
                                agent_runner=lambda: continuous_eval.agent_suite(adk=adk))
    store.append(entry)
    print(continuous_eval.log_line(entry), flush=True)

    # A human-readable summary on stderr, so the structured line stays one line.
    say = lambda text: print(text, file=sys.stderr)  # noqa: E731
    say(f"{entry['run_id']}: {entry['status'].upper()}"
        + (f"  (drill: {args.fault})" if args.fault else ""))
    for name, suite in entry["suites"].items():
        if "error" in suite:
            say(f"  {name}: ERROR {suite['error']}")
        else:
            say(f"  {name}: {suite['passed']}/{suite['total']} score {suite['score']} (gate {suite['gate']})"
                + (f"  failing {suite['failed_ids']}" if suite["failed_ids"] else ""))
            for case_id, why in (suite.get("failures") or {}).items():
                say(f"    {case_id}:")
                for metric, m in (why.get("metrics") or {}).items():
                    say(f"      {metric}: {m.get('score')} (needs {m.get('threshold')})"
                        + ("" if m.get("passed") else "  FAILED"))
                if "tool_calls" in why:
                    say(f"      tools called:   {why['tool_calls']}")
                    say(f"      tools expected: {why['expected_tool_calls']}")
                    say(f"      reply: {why.get('response', '')[:200]!r}")
                if "unreadable" in why:
                    say(f"      (result unreadable: {why['unreadable']})")
    for name, ids in entry["newly_failing"].items():
        say(f"  REGRESSION in {name}: newly failing {ids} (vs {entry.get('baseline_run_ids', {}).get(name, entry['previous_run_id'])})")
    for name, ids in entry["newly_passing"].items():
        say(f"  recovered in {name}: {ids}")
    if entry["dataset_changed"]:
        say("  note: the golden dataset changed since the previous run")
    if entry.get("criteria_changed"):
        say(f"  note: scoring criteria changed since the baseline for {entry['criteria_changed']}")
    say(f"  history: {args.history}")
    return 0 if entry["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
