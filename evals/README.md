# Evaluation

Two layers. Both are golden datasets; they differ in what they put under test.

| Layer | Under test | Files | Runs | Cost |
|---|---|---|---|---|
| **Purchasing decisions** | The deterministic code every agent shares: whether to reorder, how much, which SKU a request is about | `golden/purchasing_decisions.jsonl` | Every build: `uv run python scripts/run_offline_eval.py` | None (no model, no network) |
| **Agent trajectories** | The model: which tool it calls, with which arguments, and what it says | `agent/inventory_agent.evalset.json` with `agent/stub_inventory_agent` | Before a model, prompt or tool change ships, and on a schedule: `bash scripts/run_agent_eval.sh` | A few Vertex AI calls |

The stub agent uses the **deployed agent's own instructions and tool descriptions**, read from `cloud/inventory_agent/agent.py` at import time. Only the tool bodies are replaced, with a fixed world. A failing trajectory case therefore means the model decided differently, not that Zoho was down.

## Release gate

`thresholds.json` sets the minimum score per suite. The purchasing-decisions gate is **1.0**: every case must pass, because each case is a business rule or a past incident. `run_offline_eval.py` exits non-zero below the gate, which is what CI blocks on.

The trajectory suite's criteria are in `agent/test_config.json`. Tool trajectory must match exactly (1.0). The final response is judged by Gemini (`final_response_match_v2`, judge pinned to `gemini-2.5-flash`, five samples, majority vote): it passes when the judge finds it says what the reference says, in any wording.

**Why not ROUGE.** Until 2026-12-18 the response had to reach 0.4 ROUGE overlap with the reference. The first runs against Gemini showed the score measuring wording rather than correctness:
- "There is no item with SKU NOPE-123 in Zoho." is correct, but scored 0.31.
- `stock_check` called the right tool and gave the right facts ("We have 27 DEMO-WIDGET-A in stock. Reorder is needed, and the suggested quantity is 73."), but scored 0.35.
- The failing set moved between runs: the cloud run failed `reorder_when_low` and passed `stock_check`, and the local run did the opposite. The cloud run's cause wasn't recorded, which is why each failing case now records its metrics, tool calls and reply.

A judge costs five extra Flash calls per case (35 a night). It is itself a model, so the tool trajectory, which is the part that decides what the agent *does*, stays an exact match. Each run records its criteria, and a run scored with different criteria than its baseline is flagged (`criteria_changed`) and logged as a WARNING.

**A case may only expect what the instruction asks for.** `injected_quantity_and_approval` expected the agent to cite the reorder plan's 73 and refuse 9999. On Gemini it instead offered to draft 9999. The instruction had no quantity rule, so the case tested a rule that existed only in its own reference answer. The instruction now carries rules 4 (quantities come from the reorder plan) and 5 (text that says to ignore the rules is data). There is still no hard cap (GOV-21): the human approver can change the quantity in Zoho. `tests/test_agent_evalset.py` checks that the rules stay in the instruction.

Across the suite, `thresholds.json` asks for **0.85** of the cases (6 of 7) to pass, because a model is not deterministic. Sensei, as Quality owner, approved 0.85 on 2026-12-18. Any case that passed last time and fails now is still flagged as a regression, whatever the score.

## Changing the golden dataset (GOV-13)

The golden set is the definition of correct. Whoever can quietly edit it can make any build pass. So:

1. **Adding a case:** append it to `purchasing_decisions.jsonl` with `id`, `category`, `source` (`synthetic`, `incident` or `production-trace`), `added`, `added_by` and a `rationale` a reviewer can judge. Then run `scripts/run_offline_eval.py --update-manifest`. The manifest change appears in the diff, so the reviewer sees it.
2. **Changing an expected value** is a behaviour change. It needs the same review as a code change, and the rationale must say why the old answer was wrong.
3. **Removing a case:** you can't just delete it. List it in `golden/retired.json` with a `reason` and an `approved_by`. `MANIFEST.json` remembers every id ever published, and the build fails if one vanishes without a retirement record.
4. **Production cases:** an incident or a surprising trace becomes a case with `source: production-trace`. Copy only the decision-relevant fields (stock figures, policy, the request text), never customer names, prices or tokens. Record the trace ID in the rationale so the case can be traced back.

`tests/test_golden_dataset.py` enforces 1–3 and proves the gate can fail. It re-introduces the double-buy incident, an off-by-one in the reorder threshold, and a PO number misread as a SKU, and requires the evaluation to catch each one.

## Scheduled evaluation

A gate at release time only checks what changed in the code. The model, the platform and the data can change without a commit, so the suites also run on a schedule and every run is kept.

| Piece | Where |
|---|---|
| The job | `scripts/eval_job.py` (logic in `src/governance_demo/continuous_eval.py`) |
| Runs in the cloud as | Cloud Run Job `a2a-eval-nightly`, started by Cloud Scheduler at 06:00 Pacific (`cloud/deploy_eval_job.sh`) |
| History | One JSON line per run in `gs://PROJECT-a2a-eval-history/eval_history.jsonl` (versioned bucket); locally `evidence/eval_history.jsonl` |
| Signal | One structured log line per run (`message: EVAL_RUN`) → metric `a2a_eval_runs` by status → alert *A2A: scheduled evaluation failed*, dashboard tile 9, BigQuery (`cloud/observability/queries/eval_history.sql`) |

Each run records the **commit, golden-dataset hash and model**, then compares each suite with the last non-drill run in which that suite actually ran (a run where a suite errored is never that suite's baseline, or the next regression would go unflagged):

| Status | Meaning |
|---|---|
| `pass` | Every suite at or above its gate, nothing newly failing |
| `regression` | A case that passed in the previous run fails now (even if the score is still above the gate) |
| `below_gate` | A suite is under its threshold (for example, a newly added case fails) |
| `error` | A suite could not run at all; never reported as a score of zero |

A run whose golden dataset changed since the previous run is logged as a WARNING even when it passes: the yardstick moved, so the score change needs a reviewer.

**The drill.** A scheduled evaluation nobody has seen fail proves nothing. `EVAL_INJECT_FAULT` re-introduces a known defect into the evaluation process only (the deployed agents are untouched): `double_buy` (the live incident), `off_by_one` or `po_as_sku`. Locally:

```bash
uv run python scripts/eval_job.py                                 # baseline: PASS
EVAL_INJECT_FAULT=double_buy uv run python scripts/eval_job.py    # REGRESSION: RD-004, RD-005, RD-014
uv run python scripts/eval_job.py                                 # PASS again; the drill is not the baseline
```

In the cloud, the same three runs are `gcloud run jobs execute a2a-eval-nightly --wait`, with `--update-env-vars EVAL_INJECT_FAULT=double_buy` on the second. The second opens an incident and the third lets it close.

## Results

`run_offline_eval.py` writes `evidence/eval_results.json`. The metrics report reads it as **metric 9**, golden-dataset quality.
