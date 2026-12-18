-- Metric 9 as a trend: every scheduled evaluation run, newest first, with
-- what changed between runs (code, golden dataset, model). Drills are marked.
SELECT
  timestamp,
  jsonPayload.eval_run.run_id AS run_id,
  jsonPayload.eval_run.status AS status,
  jsonPayload.eval_run.suites.purchasing_decisions.score AS purchasing_score,
  jsonPayload.eval_run.suites.agent_trajectory.score AS agent_score,
  jsonPayload.eval_run.model AS model,
  jsonPayload.eval_run.git_sha AS git_sha,
  SUBSTR(jsonPayload.eval_run.golden_sha256, 1, 12) AS golden_dataset,
  jsonPayload.eval_run.dataset_changed AS dataset_changed,
  jsonPayload.eval_run.injected_fault AS drill_fault
FROM `PROJECT.a2a_audit.run_googleapis_com_stdout`
WHERE jsonPayload.message = 'EVAL_RUN'
  AND timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
ORDER BY timestamp DESC;
