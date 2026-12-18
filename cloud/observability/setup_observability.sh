#!/usr/bin/env bash
# Observe, in the cloud: log-based metrics, a dashboard, alert policies, and a
# BigQuery sink for long-term trends. Safe to re-run: existing objects are
# updated (metrics) or left alone (dashboard, alerts) unless --replace is given.
#
#   bash cloud/observability/setup_observability.sh                 # print the plan only
#   bash cloud/observability/setup_observability.sh --apply         # do it
#   bash cloud/observability/setup_observability.sh --apply --email you@example.com
#   bash cloud/observability/setup_observability.sh --apply --replace
#
# Reads GOOGLE_CLOUD_PROJECT (source init.sh). Needs roles: Logging Admin,
# Monitoring Editor, BigQuery Admin on the project.
#
# What it cannot do for you: Data Access audit logs for Cloud KMS (needed by
# the a2a_kms_sign_by_other metric and its alert) are off by default and are
# enabled in IAM & Admin > Audit Logs > Cloud Key Management Service > Data Read.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-}"
APPLY=false; REPLACE=false; EMAIL=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=true; shift ;;
    --replace) REPLACE=true; shift ;;
    --email) EMAIL="${2:?--email needs an address}"; shift 2 ;;
    --project) PROJECT_ID="${2:?--project needs a value}"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$PROJECT_ID" ]] || { echo "Set GOOGLE_CLOUD_PROJECT (source init.sh) or pass --project." >&2; exit 2; }

DATASET="a2a_audit"
SINK="a2a-audit-to-bigquery"
BROKER_SA="a2a-auth-broker@${PROJECT_ID}.iam.gserviceaccount.com"
SINK_FILTER='resource.type="cloud_run_revision" AND jsonPayload.audit.event:*'
EVAL_SINK="a2a-eval-to-bigquery"
EVAL_SINK_FILTER='resource.type="cloud_run_job" AND jsonPayload.message="EVAL_RUN"'
API="https://monitoring.googleapis.com/v3/projects/${PROJECT_ID}"

step() { echo; echo "=== $* ==="; }
run() { if $APPLY; then "$@"; else printf '  would run:'; printf ' %q' "$@"; echo; fi; }

step "Target: project $PROJECT_ID ($($APPLY && echo apply || echo 'plan only; pass --apply'))"

step "1. Log-based metrics"
for f in "$HERE"/metrics/*.json; do
  name="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$f")"
  # The KMS metric names the broker's service account, which differs per project.
  cfg="$(mktemp)"; sed "s/__BROKER_SA__/${BROKER_SA}/g" "$f" > "$cfg"
  if $APPLY && gcloud logging metrics describe "$name" --project "$PROJECT_ID" >/dev/null 2>&1; then
    run gcloud logging metrics update "$name" --config-from-file "$cfg" --project "$PROJECT_ID" --quiet
  else
    run gcloud logging metrics create "$name" --config-from-file "$cfg" --project "$PROJECT_ID" --quiet
  fi
  $APPLY && rm -f "$cfg"
done

step "2. Notification channel"
CHANNEL=""
if [[ -n "$EMAIL" ]]; then
  if $APPLY; then
    TOKEN="$(gcloud auth print-access-token)"
    # Re-runs reuse the channel for this address instead of adding another.
    CHANNEL="$(curl -fsS "${API}/notificationChannels?filter=type%3D%22email%22" -H "Authorization: Bearer ${TOKEN}" \
      | python3 -c 'import json,sys
email = sys.argv[1]
for c in json.load(sys.stdin).get("notificationChannels", []):
    if c.get("labels", {}).get("email_address") == email:
        print(c["name"]); break' "$EMAIL")"
  fi
  if $APPLY && [[ -n "$CHANNEL" ]]; then
    echo "  exists, reused: $CHANNEL"
  elif $APPLY; then
    CHANNEL="$(curl -fsS -X POST "${API}/notificationChannels" \
      -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
      -d "{\"type\":\"email\",\"displayName\":\"A2A on-call (${EMAIL})\",\"labels\":{\"email_address\":\"${EMAIL}\"}}" \
      | python3 -c 'import json,sys; print(json.load(sys.stdin)["name"])')"
    echo "  created $CHANNEL"
  else
    echo "  would create an email channel for $EMAIL"
  fi
else
  echo "  none (pass --email to be notified; alerts still open incidents in the console)"
fi

step "3. Alert policies"
existing_alerts=""
FAILED_ALERTS=()
if $APPLY; then
  TOKEN="$(gcloud auth print-access-token)"
  existing_alerts="$(curl -fsS "${API}/alertPolicies?pageSize=200" -H "Authorization: Bearer ${TOKEN}" \
    | python3 -c 'import json,sys; [print(p["displayName"]+"\t"+p["name"]) for p in json.load(sys.stdin).get("alertPolicies",[])]')"
fi
for f in "$HERE"/alerts/*.json; do
  display="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["displayName"])' "$f")"
  current="$(printf '%s\n' "$existing_alerts" | awk -F'\t' -v d="$display" '$1==d {print $2}')"
  if [[ -n "$current" && "$REPLACE" != true ]]; then
    echo "  exists, kept: $display"; continue
  fi
  if ! $APPLY; then echo "  would create: $display"; continue; fi
  [[ -n "$current" ]] && curl -fsS -X DELETE "https://monitoring.googleapis.com/v3/${current}" \
    -H "Authorization: Bearer ${TOKEN}" >/dev/null
  body="$(python3 -c 'import json,sys
p = json.load(open(sys.argv[1]))
if sys.argv[2]: p["notificationChannels"] = [sys.argv[2]]
print(json.dumps(p))' "$f" "$CHANNEL")"
  # Not curl -f: on a 4xx the API's own message says what is wrong, so print it
  # and carry on with the other policies rather than stopping the whole setup.
  response="$(curl -sS -w '\n%{http_code}' -X POST "${API}/alertPolicies" -H "Authorization: Bearer ${TOKEN}" \
    -H "Content-Type: application/json" -d "$body")"
  code="${response##*$'\n'}"
  if [[ "$code" == 200 ]]; then
    echo "  created: $display"
  else
    echo "  FAILED ($code): $display"
    printf '%s\n' "${response%$'\n'*}" | python3 -c 'import json,sys
try: print("    " + json.load(sys.stdin)["error"]["message"])
except Exception: print("    (no error message in the response)")'
    FAILED_ALERTS+=("$display")
  fi
done

step "4. Dashboard"
DASH_NAME="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["displayName"])' "$HERE/dashboard.json")"
existing_dash=""
if $APPLY; then
  existing_dash="$(gcloud monitoring dashboards list --project "$PROJECT_ID" \
    --filter="displayName=\"${DASH_NAME}\"" --format='value(name)' 2>/dev/null | head -1)"
fi
if [[ -n "$existing_dash" && "$REPLACE" != true ]]; then
  echo "  exists, kept: $DASH_NAME"
else
  [[ -n "$existing_dash" ]] && run gcloud monitoring dashboards delete "$existing_dash" --project "$PROJECT_ID" --quiet
  run gcloud monitoring dashboards create --config-from-file "$HERE/dashboard.json" --project "$PROJECT_ID"
fi

step "5. BigQuery sink for trends"
if $APPLY && bq --project_id "$PROJECT_ID" show "$DATASET" >/dev/null 2>&1; then
  echo "  dataset $DATASET exists"
else
  run bq --project_id "$PROJECT_ID" mk --dataset --default_table_expiration 7776000 \
    --description "A2A audit log, 90-day retention (GOV-12)" "${PROJECT_ID}:${DATASET}"
fi
if $APPLY && gcloud logging sinks describe "$SINK" --project "$PROJECT_ID" >/dev/null 2>&1; then
  echo "  sink $SINK exists"
else
  run gcloud logging sinks create "$SINK" "bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/${DATASET}" \
    --log-filter "$SINK_FILTER" --use-partitioned-tables --project "$PROJECT_ID"
fi
# Scheduled evaluation runs (cloud/deploy_eval_job.sh) go to the same dataset,
# so score trends sit beside the audit trends.
if $APPLY && gcloud logging sinks describe "$EVAL_SINK" --project "$PROJECT_ID" >/dev/null 2>&1; then
  echo "  sink $EVAL_SINK exists"
else
  run gcloud logging sinks create "$EVAL_SINK" "bigquery.googleapis.com/projects/${PROJECT_ID}/datasets/${DATASET}" \
    --log-filter "$EVAL_SINK_FILTER" --use-partitioned-tables --project "$PROJECT_ID"
fi
# Dataset-level grant through the dataset's access list (bq show -> edit ->
# bq update --source). Not `bq add-iam-policy-binding`: it supports only tables
# and views, and on a dataset it failed and stopped this script in the lab.
for sink in "$SINK" "$EVAL_SINK"; do
  if $APPLY; then
    WRITER="$(gcloud logging sinks describe "$sink" --project "$PROJECT_ID" --format='value(writerIdentity)')"
    echo "  granting ${WRITER#serviceAccount:} WRITER on $DATASET"
    acl="$(mktemp)"
    bq --project_id "$PROJECT_ID" show --format=prettyjson "${PROJECT_ID}:${DATASET}" > "$acl"
    if python3 - "$acl" "${WRITER#serviceAccount:}" <<'PY'
import json, sys
path, email = sys.argv[1], sys.argv[2]
dataset = json.load(open(path))
access = dataset.setdefault("access", [])
if any(a.get("userByEmail") == email and a.get("role") in ("WRITER", "roles/bigquery.dataEditor") for a in access):
    sys.exit(1)                      # already granted: nothing to update
access.append({"role": "WRITER", "userByEmail": email})
json.dump(dataset, open(path, "w"))
PY
    then
      bq --project_id "$PROJECT_ID" update --source "$acl" "${PROJECT_ID}:${DATASET}" >/dev/null
    else
      echo "    already granted"
    fi
    rm -f "$acl"
  else
    echo "  would grant $sink's writer identity WRITER on $DATASET (dataset access list)"
  fi
done

step "Done"
if (( ${#FAILED_ALERTS[@]} )); then
  echo "  Alert policies NOT created: ${FAILED_ALERTS[*]}"
  echo "  Fix the reported error and re-run with --apply; existing objects are kept."
fi
echo "Dashboard: https://console.cloud.google.com/monitoring/dashboards?project=${PROJECT_ID}"
echo "Trend queries: cloud/observability/queries/ (replace PROJECT)."
(( ${#FAILED_ALERTS[@]} == 0 ))
