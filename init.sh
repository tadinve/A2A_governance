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

export GOOGLE_CLOUD_PROJECT=agentswarm-975   # the one GCP project for everything; edit here when it changes
# A region, not "global": Agent Engine, Cloud Run, KMS and Artifact Registry are regional.
export GOOGLE_CLOUD_LOCATION=us-central1
export GOOGLE_GENAI_USE_VERTEXAI=True
