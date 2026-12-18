-- Metrics 5 and 6 as a trend: checks started -> drafts awaiting approval ->
-- approved / rejected -> orders placed, per day, from the purchasing UI.
SELECT
  DATE(timestamp) AS day,
  COUNTIF(jsonPayload.audit.event = 'CHECK_STARTED') AS checks,
  COUNTIF(jsonPayload.audit.event = 'APPROVED') AS approved,
  COUNTIF(jsonPayload.audit.event = 'REJECTED') AS rejected,
  COUNTIF(jsonPayload.audit.event = 'ORDER_CREATED') AS placed,
  COUNTIF(jsonPayload.audit.event = 'SEPARATION_OF_DUTIES_DENIED') AS self_approval_attempts,
  SAFE_DIVIDE(COUNTIF(jsonPayload.audit.event = 'ORDER_CREATED'),
              COUNTIF(jsonPayload.audit.event = 'CHECK_STARTED')) AS completion_rate
FROM `PROJECT.a2a_audit.run_googleapis_com_stdout`
WHERE jsonPayload.audit.component = 'inventory-ui'
  AND timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
GROUP BY day
ORDER BY day DESC;
