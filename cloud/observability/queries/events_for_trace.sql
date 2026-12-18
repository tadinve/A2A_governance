-- Logs -> trace and back: every audit event a single request caused.
-- Paste a trace id from Cloud Trace (32 hex characters).
DECLARE trace_id STRING DEFAULT 'TRACE_ID';
SELECT timestamp, jsonPayload.audit.component, jsonPayload.audit.event, severity
FROM `PROJECT.a2a_audit.run_googleapis_com_stdout`
WHERE jsonPayload.audit.trace_id = trace_id
ORDER BY timestamp;
