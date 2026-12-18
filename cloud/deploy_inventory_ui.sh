#!/usr/bin/env bash
# Deploy the Inventory & Purchasing UI to Cloud Run.
#
# The UI is where a human reviews and approves a draft, so its state is the
# evidence that approval happened. Design rule: no state inside compute. Runs,
# drafts, approvals, submission claims, the activity log and the operator's
# pause record live in Firestore (INVENTORY_UI_STORE=firestore,
# KILL_SWITCH_STORE=firestore), never on the instance. So the service:
#
#   * scales to zero when idle (min-instances 0) and costs nothing, without
#     losing a pending approval -- the instance holds nothing worth keeping;
#   * survives a new revision, a rollback and the reaper the same way;
#   * keeps max-instances 1 for now. Firestore would allow more (every
#     guarantee is a Firestore create() or transaction, not an instance lock);
#     raise it once a multi-instance test exists.
set -euo pipefail

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:?set GOOGLE_CLOUD_PROJECT}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
SERVICE="a2a-inventory-ui"
SA_NAME="a2a-inventory-ui"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)"
# The Google Cloud client libraries live in ~/venv/a2agov-cloud, not the system python3.
PY="$HOME/venv/a2agov-cloud/bin/python"

step() { echo; echo "=== $* ==="; }
info() { echo "    $*"; }

# A service account is not referenceable in an IAM policy the instant it is
# created. For a few seconds afterwards Secret Manager answers "Service
# account ... does not exist" with HTTP 400 -- propagation, not a real error,
# but indistinguishable from one by exit status, so under `set -e` it aborted
# the deployment at the first grant on every freshly built project. The two
# project-level bindings below tolerated this already by discarding failures
# with `|| true`; the secret bindings must not, because the UI genuinely
# cannot read its Zoho endpoint or its session secret without them.
retry_iam() {
  local attempt
  for attempt in 1 2 3 4 5; do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 5
  done
  # Final attempt with output shown, so a real failure reports its own reason
  # rather than being hidden behind the retries.
  "$@" >/dev/null
}

step "Service account"
if gcloud iam service-accounts describe "$SA_EMAIL" --project "$PROJECT_ID" >/dev/null 2>&1; then
  info "exists: $SA_EMAIL"
else
  gcloud iam service-accounts create "$SA_NAME" --project "$PROJECT_ID" \
    --display-name "A2A Inventory UI" \
    --description "Runs the purchasing UI; holds no signing key" >/dev/null
  info "created: $SA_EMAIL"
fi

step "Granting only what the UI actually needs"
# The Zoho MCP endpoint URLs. The UI never sees a Zoho credential itself.
for secret in zoho-invread-mcp-url zoho-procurewrite-mcp-url; do
  if gcloud secrets describe "$secret" --project "$PROJECT_ID" >/dev/null 2>&1; then
    retry_iam gcloud secrets add-iam-policy-binding "$secret" --project "$PROJECT_ID" \
      --member "serviceAccount:${SA_EMAIL}" \
      --role roles/secretmanager.secretAccessor
    info "secretAccessor on $secret"
  else
    info "WARNING: secret $secret not found; run cloud/setup_zoho_secrets.py"
  fi
done
# Reads IAM policy to render the live security plane, and exports traces.
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member "serviceAccount:${SA_EMAIL}" \
  --role roles/cloudtrace.agent --condition=None >/dev/null 2>&1 || true
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member "serviceAccount:${SA_EMAIL}" \
  --role roles/iam.securityReviewer --condition=None >/dev/null 2>&1 || true
info "cloudtrace.agent, iam.securityReviewer"

# State: Firestore, not the instance (design rule: no state inside compute).
# datastore.user reads and writes documents and nothing broader. Not swallowed
# like the two above: without it every page load fails.
bash "$REPO_ROOT/cloud/ensure_firestore.sh" "$PROJECT_ID" "$REGION"
retry_iam gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member "serviceAccount:${SA_EMAIL}" --role roles/datastore.user --condition=None --quiet
info "datastore.user (Firestore: runs, drafts, approvals, pause record)"

step "Session secret"
# Cookies are signed with this. Generated in the container by default, which on
# Cloud Run means it changes whenever the instance restarts and logs everyone
# out; holding it in Secret Manager keeps sessions valid across restarts.
if ! gcloud secrets describe a2a-ui-session-secret --project "$PROJECT_ID" >/dev/null 2>&1; then
  python3 -c "import secrets; print(secrets.token_hex(32))" \
    | gcloud secrets create a2a-ui-session-secret --project "$PROJECT_ID" \
        --data-file=- --replication-policy=automatic >/dev/null
  info "created a2a-ui-session-secret"
else
  info "a2a-ui-session-secret exists"
fi
retry_iam gcloud secrets add-iam-policy-binding a2a-ui-session-secret --project "$PROJECT_ID" \
  --member "serviceAccount:${SA_EMAIL}" \
  --role roles/secretmanager.secretAccessor

step "Finding the deployed Inventory Agent to connect the UI to"
# The whole point of "agent" execution mode: the UI's Check Inventory action
# calls this resource over its real invocation path -- Human -> UI ->
# Inventory Agent -> Zoho -- rather than reading Zoho directly under the UI's
# own service account. Resolved once, here, and passed in as an env var
# rather than looked up live on every request.
INVENTORY_AGENT_RESOURCE="$("$PY" - "$PROJECT_ID" "$REGION" <<'PYEOF'
import sys
import google.auth, google.auth.transport.requests
project, region = sys.argv[1], sys.argv[2]
creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
session = google.auth.transport.requests.AuthorizedSession(creds)
url = f"https://{region}-aiplatform.googleapis.com/v1beta1/projects/{project}/locations/{region}/reasoningEngines"
for engine in session.get(url, timeout=60).json().get("reasoningEngines", []):
    if engine.get("displayName") == "Inventory Agent":
        print(engine["name"])
        break
PYEOF
)"
if [[ -n "$INVENTORY_AGENT_RESOURCE" ]]; then
  info "found: $INVENTORY_AGENT_RESOURCE"
  # Cloud Run IAM (roles/run.invoker on the UI service) is a separate surface
  # from this: this grant is what lets the UI's identity invoke the agent's
  # reasoningEngine once a request already reached the UI.
  "$PY" "$REPO_ROOT/cloud/iam_binding.py" --resource "$INVENTORY_AGENT_RESOURCE"     --member "serviceAccount:${SA_EMAIL}" --role roles/aiplatform.user >/dev/null
  info "granted roles/aiplatform.user to $SA_EMAIL on it"
else
  info "WARNING: Inventory Agent is not deployed yet. The UI will fall back to"
  info "  EXECUTION_MODE=direct until it exists and this script runs again."
fi

step "Artifact Registry repository"
if ! gcloud artifacts repositories describe a2a-demo \
     --location "$REGION" --project "$PROJECT_ID" >/dev/null 2>&1; then
  gcloud artifacts repositories create a2a-demo --repository-format=docker \
    --location "$REGION" --project "$PROJECT_ID" \
    --description "A2A governance demo images" >/dev/null
fi
# Content-addressed, not timestamped. A timestamp tag meant every run produced
# a new image and therefore a new Cloud Run revision even when nothing had
# changed -- and a new revision starts an empty database, so merely re-running
# this script destroyed every approval record and submission idempotency claim
# it had. The tag is now a digest of exactly what the Dockerfile copies in, so
# an unchanged checkout yields the same tag, the build is skipped, and the
# running instance is left alone.
#
# Paths are hashed relative to the repo root so the digest does not depend on
# where the checkout happens to live -- the same commit gives the same tag from
# a laptop or from Cloud Shell.
if command -v shasum >/dev/null 2>&1; then SHA_CMD=(shasum -a 256); else SHA_CMD=(sha256sum); fi
source_digest() {
  (
    cd "$REPO_ROOT" && find src config cloud/inventory_agent cloud/inventory_ui \
      -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -path '*/.venv/*' \
      -print0 2>/dev/null | sort -z | xargs -0 "${SHA_CMD[@]}"
  ) | "${SHA_CMD[@]}" | cut -c1-12
}
IMAGE_TAG="$(source_digest)"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/a2a-demo/${SERVICE}:${IMAGE_TAG}"

step "Building the image"
if gcloud artifacts docker images describe "$IMAGE" --project "$PROJECT_ID" >/dev/null 2>&1; then
  info "already built from this source: $IMAGE_TAG"
else
  gcloud builds submit "$REPO_ROOT" \
    --project "$PROJECT_ID" --region "$REGION" \
    --config "$REPO_ROOT/cloud/inventory_ui/cloudbuild.yaml" \
    --substitutions "_IMAGE=${IMAGE}" --quiet
  info "built $IMAGE"
fi

ZOHO_ORGANIZATION_ID="${ZOHO_ORGANIZATION_ID:-}"
DEMO_SKU="${DEMO_SKU:-DEMO-WIDGET-A}"
ZOHO_REORDER_POLICY="${ZOHO_REORDER_POLICY:-{\"DEMO-WIDGET-A\":{\"target_stock\":100,\"min_order_quantity\":1}}}"
# Only set to "agent" once there is a deployed agent to call; otherwise the
# Check Inventory action would fail every time instead of degrading to the
# still-real direct-Zoho path.
EXECUTION_MODE="direct"
[[ -n "$INVENTORY_AGENT_RESOURCE" ]] && EXECUTION_MODE="agent"

# The UI is --no-allow-unauthenticated, so a browser reaches it through
# `gcloud run services proxy` on localhost; its Origin must be trusted or the
# same-origin check refuses every action. Exact origins, comma-separated.
TRUSTED_ORIGINS="${TRUSTED_ORIGINS:-http://localhost:8080,http://127.0.0.1:8080}"
ENV_VARS="^@^GOOGLE_CLOUD_PROJECT=${PROJECT_ID}@GOOGLE_CLOUD_LOCATION=${REGION}@TRACE_EXPORTER=gcp@ZOHO_ORGANIZATION_ID=${ZOHO_ORGANIZATION_ID}@DEMO_SKU=${DEMO_SKU}@ZOHO_REORDER_POLICY=${ZOHO_REORDER_POLICY}@EXECUTION_MODE=${EXECUTION_MODE}@INVENTORY_AGENT_RESOURCE=${INVENTORY_AGENT_RESOURCE}@TRUSTED_ORIGINS=${TRUSTED_ORIGINS}@WRITES_PAUSED=${WRITES_PAUSED:-false}@INVENTORY_UI_STORE=firestore@KILL_SWITCH_STORE=firestore"

# One label records the entire desired state -- the image and every environment
# variable -- so "does this actually need redeploying?" is a single comparison
# instead of a field-by-field diff against the running revision. Anything that
# would change the container changes this digest; anything that would not,
# does not, and the instance (and its approval database) survives untouched.
# Scale to zero by default so an idle UI costs nothing; its state is in
# Firestore, so nothing is lost. A warm instance only avoids the cold start of
# the first request, for a live demo:  UI_MIN_INSTANCES=1 bash cloud/deploy_inventory_ui.sh
UI_MIN_INSTANCES="${UI_MIN_INSTANCES:-0}"
DESIRED_CONFIG="$(printf '%s' "${IMAGE}|${ENV_VARS}|min=${UI_MIN_INSTANCES}" | "${SHA_CMD[@]}" | cut -c1-12)"
CURRENT_CONFIG="$(gcloud run services describe "$SERVICE" \
  --project "$PROJECT_ID" --region "$REGION" \
  --format='value(metadata.labels.a2aconfig)' 2>/dev/null || true)"

step "Deploying (single instance, authenticated access only)"
if [[ -n "$CURRENT_CONFIG" && "$CURRENT_CONFIG" == "$DESIRED_CONFIG" ]]; then
  info "already serving this exact image and configuration ($DESIRED_CONFIG)"
  info "no new revision: the approval database on the running instance survives"
else
  gcloud run deploy "$SERVICE" \
    --project "$PROJECT_ID" --region "$REGION" \
    --image "$IMAGE" \
    --service-account "$SA_EMAIL" \
    --no-allow-unauthenticated \
    --min-instances "$UI_MIN_INSTANCES" --max-instances 1 --timeout 300 \
    --no-cpu-throttling \
    --labels "a2aconfig=${DESIRED_CONFIG}" \
    --set-secrets "SESSION_SECRET=a2a-ui-session-secret:latest" \
    --set-env-vars "$ENV_VARS" \
    --quiet
  info "execution mode: $EXECUTION_MODE"
fi

step "Letting the operator running this script open the UI"
# --no-allow-unauthenticated (correctly) means Cloud Run checks IAM before the
# UI's own login screen is ever reached. Previously this printed a manual
# `gcloud ... add-iam-policy-binding` command and stopped there; on an
# ephemeral account that changes every lab, an instruction nobody runs is the
# same as not granting it.
OPERATOR="$(gcloud config get-value account 2>/dev/null)"
if [[ -n "$OPERATOR" && "$OPERATOR" != "(unset)" ]]; then
  gcloud run services add-iam-policy-binding "$SERVICE" \
    --project "$PROJECT_ID" --region "$REGION" \
    --member "user:${OPERATOR}" --role roles/run.invoker --quiet >/dev/null
  info "granted roles/run.invoker to $OPERATOR"
else
  info "WARNING: could not determine the active account; grant roles/run.invoker by hand"
fi

URL="$(gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" --format='value(status.url)')"
step "Deployed"
info "url  : $URL"
info "auth : --no-allow-unauthenticated. Grant a different human the same way:"
info "       gcloud run services add-iam-policy-binding $SERVICE --region $REGION \\"
info "         --member user:SOMEONE@example.com --role roles/run.invoker"
echo
echo "INVENTORY_UI_URL=$URL"
