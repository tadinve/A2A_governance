# Trend queries over the audit log in BigQuery

`setup_observability.sh` creates dataset `a2a_audit` and a log sink that copies
every audit line from the Cloud Run services into it. Cloud Logging names the
table after the log: for Cloud Run stdout that is `run_googleapis_com_stdout`
(partitioned). Confirm the name after the first export arrives
(`bq ls a2a_audit`), then replace `PROJECT` in the queries.

Logs answer "what happened"; these queries turn months of them into trends that
Cloud Monitoring's retention does not keep.
