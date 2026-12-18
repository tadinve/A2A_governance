# Source this in every terminal, from the project root:  source init.sh
# Keeps the Python env outside the project (no .venv here, ever).
#   ~/venv/a2agov        local demo, tests, evidence tools   (this project)
#   ~/venv/a2agov-cloud  deploy tooling: adk, KMS, Secret Manager (cloud/)
# First time:  uv sync   and   UV_PROJECT_ENVIRONMENT="$HOME/venv/a2agov-cloud" uv sync --project cloud
# Deploy state (broker URL, KMS key) is loaded by `source activate.sh`.
export UV_PROJECT_ENVIRONMENT="$HOME/venv/a2agov"
export A2AGOV_CLOUD_ENV="$HOME/venv/a2agov-cloud"
if [ -f "$UV_PROJECT_ENVIRONMENT/bin/activate" ]; then
  source "$UV_PROJECT_ENVIRONMENT/bin/activate"
fi

export GOOGLE_CLOUD_PROJECT=qwiklabs-gcp-03-718c611adc54   # the one GCP project for everything; edit here when it changes
# A region, not "global": Agent Engine, Cloud Run, KMS and Artifact Registry are regional.
export GOOGLE_CLOUD_LOCATION=us-central1
export GOOGLE_GENAI_USE_VERTEXAI=True
gcloud config set project "$GOOGLE_CLOUD_PROJECT" 2>/dev/null

# Lab project (qwiklabs-...): its account expires, so check the logins on every source.
# Note: this sets the active gcloud project for the whole machine, not just this terminal.
gcloud projects describe "$GOOGLE_CLOUD_PROJECT" >/dev/null 2>&1 || gcloud auth login
gcloud config set project "$GOOGLE_CLOUD_PROJECT" 2>/dev/null
# Application Default Credentials (used by the Python tooling and ADK) must be the
# same lab account: set-quota-project is refused when they belong to an account
# that cannot use this project, e.g. a personal account from other work.
if ! gcloud auth application-default print-access-token >/dev/null 2>&1 \
   || ! gcloud auth application-default set-quota-project "$GOOGLE_CLOUD_PROJECT" >/dev/null 2>&1; then
  echo "Application Default Credentials are missing or belong to another account."
  echo "Log in as: $(gcloud config get-value account 2>/dev/null)"
  gcloud auth application-default login \
    && gcloud auth application-default set-quota-project "$GOOGLE_CLOUD_PROJECT" >/dev/null
fi
