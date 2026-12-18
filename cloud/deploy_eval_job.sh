#!/usr/bin/env bash
# Continuous evaluation in the cloud: a Cloud Run Job that runs the evaluation
# suites, started nightly by Cloud Scheduler, with its history in Cloud Storage.
#
#   bash cloud/deploy_eval_job.sh                  # print the plan only
#   bash cloud/deploy_eval_job.sh --apply          # build and deploy
#   bash cloud/deploy_eval_job.sh --apply --no-agent   # golden suite only, no model calls
#
# Reads GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION (source init.sh).
# Needs: Cloud Run Admin, Cloud Scheduler Admin, Cloud Build Editor,
# Artifact Registry Admin, Storage Admin, Service Account Admin, Project IAM Admin.
#
# Then run it once by hand, run the drill, and watch the alert
# (setup_observability.sh must have been applied for the metric and alert):
#
#   gcloud run jobs execute a2a-eval-nightly --region "$GOOGLE_CLOUD_LOCATION" --wait
#   gcloud run jobs execute a2a-eval-nightly --region "$GOOGLE_CLOUD_LOCATION" --wait \
#       --update-env-vars EVAL_INJECT_FAULT=double_buy     # fails on purpose; alert fires
#   gcloud run jobs execute a2a-eval-nightly --region "$GOOGLE_CLOUD_LOCATION" --wait
#                                                         # recovers; incident auto-closes
#   gcloud storage cat "gs://${GOOGLE_CLOUD_PROJECT}-a2a-eval-history/eval_history.jsonl"
set -euo pipefail

APPLY=false; INCLUDE_AGENT=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=true; shift ;;
    --no-agent) INCLUDE_AGENT=0; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:?source init.sh first}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
[[ "$REGION" == "global" ]] && REGION="us-central1"   # Cloud Run and Scheduler need a region
JOB="a2a-eval-nightly"
SCHEDULE="${EVAL_SCHEDULE:-0 6 * * *}"                 # 06:00 Pacific, before the working day
TIME_ZONE="America/Los_Angeles"
MODEL="${MODEL:-gemini-2.5-flash}"
SA_NAME="a2a-eval-job"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
BUCKET="${PROJECT_ID}-a2a-eval-history"
HISTORY_URI="gs://${BUCKET}/eval_history.jsonl"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
GIT_SHA="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/a2a-demo/eval-job:${GIT_SHA}"

step() { echo; echo "=== $* ==="; }
run() { if $APPLY; then "$@"; else printf '  would run:'; printf ' %q' "$@"; echo; fi; }
exists() { $APPLY && "$@" >/dev/null 2>&1; }

if $APPLY && [[ -n "$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null)" ]]; then
  echo "Uncommitted changes: the image tag is the commit ($GIT_SHA), so commit first." >&2
  exit 1
fi

step "Target: project $PROJECT_ID, region $REGION ($($APPLY && echo apply || echo 'plan only; pass --apply'))"
echo "  job $JOB, schedule '$SCHEDULE' $TIME_ZONE, agent suite $([[ $INCLUDE_AGENT == 1 ]] && echo "on ($MODEL)" || echo off)"
echo "  image $IMAGE"
echo "  history $HISTORY_URI"

step "1. APIs"
run gcloud services enable run.googleapis.com cloudscheduler.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com storage.googleapis.com \
  aiplatform.googleapis.com --project "$PROJECT_ID"

step "2. Service account (runs the job and is the scheduler's caller)"
if exists gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT_ID"; then
  echo "  exists: $SA_EMAIL"
else
  run gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT_ID" \
    --display-name "A2A evaluation job" \
    --description "Runs the scheduled evaluation; no Zoho or signing access"
  $APPLY && sleep 10   # a new service account takes a moment to be usable in IAM policies
fi
# Least privilege: call Vertex AI for the agent suite, write its own logs. No
# Secret Manager, no KMS, no Zoho connector: the suites never touch them.
for role in roles/aiplatform.user roles/logging.logWriter; do
  run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${SA_EMAIL}" --role "$role" --condition None --quiet
done

step "3. History bucket (versioned: an overwritten history can be recovered)"
if exists gcloud storage buckets describe "gs://${BUCKET}" --project "$PROJECT_ID"; then
  echo "  exists: gs://${BUCKET}"
else
  run gcloud storage buckets create "gs://${BUCKET}" --project "$PROJECT_ID" \
    --location "$REGION" --uniform-bucket-level-access
  run gcloud storage buckets update "gs://${BUCKET}" --versioning
fi
run gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member "serviceAccount:${SA_EMAIL}" --role roles/storage.objectAdmin

step "4. Image"
if exists gcloud artifacts repositories describe a2a-demo --location "$REGION" --project "$PROJECT_ID"; then
  echo "  repository a2a-demo exists"
else
  run gcloud artifacts repositories create a2a-demo --repository-format=docker \
    --location "$REGION" --project "$PROJECT_ID" --description "A2A governance demo images"
fi
if exists gcloud artifacts docker images describe "$IMAGE" --project "$PROJECT_ID"; then
  echo "  already built for commit $GIT_SHA"
else
  run gcloud builds submit "$REPO_ROOT" --project "$PROJECT_ID" --region "$REGION" \
    --config "$REPO_ROOT/cloud/eval_job/cloudbuild.yaml" \
    --substitutions "_IMAGE=${IMAGE},_GIT_SHA=${GIT_SHA}" --quiet
fi

step "5. Cloud Run Job"
# --max-retries 0: a failed evaluation is a result, not a transient error. A
# retry would run the same code against the same data and bury the failure.
run gcloud run jobs deploy "$JOB" --project "$PROJECT_ID" --region "$REGION" \
  --image "$IMAGE" --service-account "$SA_EMAIL" \
  --max-retries 0 --task-timeout 1800 --memory 1Gi \
  --set-env-vars "EVAL_HISTORY_URI=${HISTORY_URI},EVAL_INCLUDE_AGENT=${INCLUDE_AGENT},MODEL=${MODEL},GOOGLE_GENAI_USE_VERTEXAI=True,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION}" \
  --labels "component=eval-job,git-sha=${GIT_SHA}"
run gcloud run jobs add-iam-policy-binding "$JOB" --project "$PROJECT_ID" --region "$REGION" \
  --member "serviceAccount:${SA_EMAIL}" --role roles/run.invoker

step "6. Cloud Scheduler"
RUN_URI="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${JOB}:run"
if exists gcloud scheduler jobs describe "$JOB" --location "$REGION" --project "$PROJECT_ID"; then
  run gcloud scheduler jobs update http "$JOB" --location "$REGION" --project "$PROJECT_ID" \
    --schedule "$SCHEDULE" --time-zone "$TIME_ZONE" --uri "$RUN_URI" --http-method POST \
    --oauth-service-account-email "$SA_EMAIL"
else
  run gcloud scheduler jobs create http "$JOB" --location "$REGION" --project "$PROJECT_ID" \
    --schedule "$SCHEDULE" --time-zone "$TIME_ZONE" --uri "$RUN_URI" --http-method POST \
    --oauth-service-account-email "$SA_EMAIL" \
    --description "Nightly evaluation of the A2A governance agents"
fi

step "Done"
echo "Run now:   gcloud run jobs execute $JOB --region $REGION --wait"
echo "Drill:     gcloud run jobs execute $JOB --region $REGION --wait --update-env-vars EVAL_INJECT_FAULT=double_buy"
echo "History:   gcloud storage cat $HISTORY_URI"
echo "Logs:      gcloud logging read 'jsonPayload.message=\"EVAL_RUN\"' --project $PROJECT_ID --limit 5"
