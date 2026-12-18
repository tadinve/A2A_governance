#!/usr/bin/env bash
# The reaper: a Cloud Run Job that deletes the deployments that bill while idle
# (this repo's Agent Runtime agents and a2a-* Cloud Run services), started by Cloud Scheduler at the
# top of every even hour. Redeploy with `bash deploy_to_gcp.sh` when needed.
#
#   bash cloud/deploy_reaper.sh                 # print the plan only
#   bash cloud/deploy_reaper.sh --apply         # build and deploy
#
# Reads GOOGLE_CLOUD_PROJECT and GOOGLE_CLOUD_LOCATION (source init.sh).
# Settings (environment, read at deploy time):
#   REAPER_SCHEDULE         cron, default '0 */2 * * *' (every even hour, Pacific)
#   REAPER_MIN_AGE_MINUTES  skip anything changed this recently, default 30; 0 = delete everything
#   REAPER_KEEP             comma-separated names never to delete
#
# Operating it:
#   gcloud run jobs execute a2a-reaper --region "$GOOGLE_CLOUD_LOCATION" --wait   # reap now
#   gcloud scheduler jobs pause  a2a-reaper --location "$GOOGLE_CLOUD_LOCATION"    # long session: hold off
#   gcloud scheduler jobs resume a2a-reaper --location "$GOOGLE_CLOUD_LOCATION"
#   python cloud/reaper/reaper.py                    # locally: what would it delete right now?
set -euo pipefail

APPLY=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply) APPLY=true; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:?source init.sh first}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
[[ "$REGION" == "global" ]] && REGION="us-central1"
JOB="a2a-reaper"
SCHEDULE="${REAPER_SCHEDULE:-0 */2 * * *}"
TIME_ZONE="America/Los_Angeles"
MIN_AGE="${REAPER_MIN_AGE_MINUTES:-30}"
KEEP="${REAPER_KEEP:-}"
SA_NAME="a2a-reaper"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
GIT_SHA="$(git -C "$REPO_ROOT" rev-parse --short HEAD 2>/dev/null || echo unknown)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/a2a-demo/reaper:${GIT_SHA}"

step() { echo; echo "=== $* ==="; }
run() { if $APPLY; then "$@"; else printf '  would run:'; printf ' %q' "$@"; echo; fi; }
exists() { $APPLY && "$@" >/dev/null 2>&1; }

if $APPLY && [[ -n "$(git -C "$REPO_ROOT" status --porcelain 2>/dev/null)" ]]; then
  echo "Uncommitted changes: the image tag is the commit ($GIT_SHA), so commit first." >&2
  exit 1
fi

step "Target: project $PROJECT_ID, region $REGION ($($APPLY && echo apply || echo 'plan only; pass --apply'))"
echo "  job $JOB, schedule '$SCHEDULE' $TIME_ZONE"
echo "  deletes: this repo's agents (Agent Runtime) and a2a-* Cloud Run services changed more than $MIN_AGE min ago"
echo "  keeps:   jobs, schedules, KMS, secrets, images, BigQuery, logging/monitoring config${KEEP:+, and $KEEP}"

step "1. APIs"
run gcloud services enable run.googleapis.com cloudscheduler.googleapis.com \
  cloudbuild.googleapis.com artifactregistry.googleapis.com aiplatform.googleapis.com --project "$PROJECT_ID"

step "2. Service account (runs the job and is the scheduler's caller)"
if exists gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT_ID"; then
  echo "  exists: $SA_EMAIL"
else
  run gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT_ID" \
    --display-name "A2A reaper" --description "Deletes idle-billing deployments on a schedule"
  $APPLY && sleep 10
fi
# Delete agents (aiplatform.user includes reasoningEngines.delete) and Cloud Run
# services (run.developer); write its own logs. Nothing else.
for role in roles/aiplatform.user roles/run.developer roles/logging.logWriter; do
  run gcloud projects add-iam-policy-binding "$PROJECT_ID" \
    --member "serviceAccount:${SA_EMAIL}" --role "$role" --condition None --quiet
done

step "3. Image"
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
    --config "$REPO_ROOT/cloud/reaper/cloudbuild.yaml" --substitutions "_IMAGE=${IMAGE}" --quiet
fi

step "4. Cloud Run Job"
# ^|^ as the list separator: REAPER_KEEP itself contains commas.
run gcloud run jobs deploy "$JOB" --project "$PROJECT_ID" --region "$REGION" \
  --image "$IMAGE" --service-account "$SA_EMAIL" \
  --max-retries 1 --task-timeout 600 --memory 512Mi \
  --set-env-vars "^|^REAPER_APPLY=1|REAPER_MIN_AGE_MINUTES=${MIN_AGE}|REAPER_KEEP=${KEEP}|GOOGLE_CLOUD_PROJECT=${PROJECT_ID}|GOOGLE_CLOUD_LOCATION=${REGION}" \
  --labels "component=reaper,git-sha=${GIT_SHA}"
run gcloud run jobs add-iam-policy-binding "$JOB" --project "$PROJECT_ID" --region "$REGION" \
  --member "serviceAccount:${SA_EMAIL}" --role roles/run.invoker

step "5. Cloud Scheduler"
RUN_URI="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${JOB}:run"
if exists gcloud scheduler jobs describe "$JOB" --location "$REGION" --project "$PROJECT_ID"; then
  run gcloud scheduler jobs update http "$JOB" --location "$REGION" --project "$PROJECT_ID" \
    --schedule "$SCHEDULE" --time-zone "$TIME_ZONE" --uri "$RUN_URI" --http-method POST \
    --oauth-service-account-email "$SA_EMAIL"
else
  run gcloud scheduler jobs create http "$JOB" --location "$REGION" --project "$PROJECT_ID" \
    --schedule "$SCHEDULE" --time-zone "$TIME_ZONE" --uri "$RUN_URI" --http-method POST \
    --oauth-service-account-email "$SA_EMAIL" \
    --description "Delete idle-billing deployments (agents, Cloud Run services)"
fi

step "Done"
echo "Reap now:  gcloud run jobs execute $JOB --region $REGION --wait"
echo "Hold off:  gcloud scheduler jobs pause $JOB --location $REGION   (resume to re-enable)"
echo "Redeploy:  bash deploy_to_gcp.sh $PROJECT_ID"
echo "Logs:      gcloud logging read 'jsonPayload.message=\"REAPER_RUN\"' --project $PROJECT_ID --limit 3"
