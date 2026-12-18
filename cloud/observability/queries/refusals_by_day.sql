-- Metric 7 as a trend: refused requests per day, by component and route.
SELECT
  DATE(timestamp) AS day,
  jsonPayload.audit.component AS component,
  jsonPayload.audit.route AS route,
  COUNT(*) AS refused
FROM `PROJECT.a2a_audit.run_googleapis_com_stdout`
WHERE jsonPayload.audit.event = 'REQUEST_DENIED'
  AND timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
GROUP BY day, component, route
ORDER BY day DESC, refused DESC;
