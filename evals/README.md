# Evaluation

Two layers. Both are golden datasets; they differ in what they put under test.

| Layer | Under test | Files | Runs | Cost |
|---|---|---|---|---|
| **Purchasing decisions** | The deterministic code every agent shares: whether to reorder, how much, which SKU a request is about | `golden/purchasing_decisions.jsonl` | Every build: `uv run python scripts/run_offline_eval.py` | None (no model, no network) |
| **Agent trajectories** | The model: which tool it calls, with which arguments, and what it says | `agent/inventory_agent.evalset.json` with `agent/stub_inventory_agent` | Before a model, prompt or tool change ships, and on a schedule: `bash scripts/run_agent_eval.sh` | A few Vertex AI calls |

The stub agent uses the **deployed agent's own instructions and tool descriptions**, read from `cloud/inventory_agent/agent.py` at import time. Only the tool bodies are replaced, with a fixed world. A failing trajectory case therefore means the model decided differently, not that Zoho was down.

## Release gate

`thresholds.json` sets the minimum score per suite. The purchasing-decisions gate is **1.0**: every case must pass, because each case is a business rule or a past incident. `run_offline_eval.py` exits non-zero below the gate, which is what CI blocks on.

The trajectory suite's criteria are in `agent/test_config.json`. Tool trajectory must match exactly (1.0); the final response must reach a 0.4 ROUGE overlap with the reference, because wording legitimately varies.

## Changing the golden dataset (GOV-13)

The golden set is the definition of correct. Whoever can quietly edit it can make any build pass. So:

1. **Adding a case:** append it to `purchasing_decisions.jsonl` with `id`, `category`, `source` (`synthetic`, `incident` or `production-trace`), `added`, `added_by` and a `rationale` a reviewer can judge. Then run `scripts/run_offline_eval.py --update-manifest`. The manifest change appears in the diff, so the reviewer sees it.
2. **Changing an expected value** is a behaviour change. It needs the same review as a code change, and the rationale must say why the old answer was wrong.
3. **Removing a case:** you can't just delete it. List it in `golden/retired.json` with a `reason` and an `approved_by`. `MANIFEST.json` remembers every id ever published, and the build fails if one vanishes without a retirement record.
4. **Production cases:** an incident or a surprising trace becomes a case with `source: production-trace`. Copy only the decision-relevant fields (stock figures, policy, the request text), never customer names, prices or tokens. Record the trace ID in the rationale so the case can be traced back.

`tests/test_golden_dataset.py` enforces 1–3 and proves the gate can fail. It re-introduces the double-buy incident, an off-by-one in the reorder threshold, and a PO number misread as a SKU, and requires the evaluation to catch each one.

## Results

`run_offline_eval.py` writes `evidence/eval_results.json`. The metrics report reads it as **metric 9**, golden-dataset quality.
