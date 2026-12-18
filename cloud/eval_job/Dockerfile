# Scheduled evaluation job (Cloud Run Job a2a-eval-nightly). Runs the golden
# purchasing suite against the real governance code and, when enabled, the ADK
# trajectory suite against the real agent instructions on Vertex AI. Holds no
# Zoho credential and no signing key: it touches neither Zoho nor the broker.
FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# The same locked dependency set as cloud/ (ADK 2.6, PyJWT, requests, GCS client).
COPY cloud/pyproject.toml cloud/uv.lock cloud/.python-version /app/cloud/
RUN uv sync --project /app/cloud --frozen --no-dev

# Only what the suites read: the shared governance code, the golden data, the
# evalset and stub agent, and the job entrypoint.
COPY src/ /app/src/
COPY evals/ /app/evals/
COPY cloud/inventory_agent/ /app/cloud/inventory_agent/
COPY scripts/eval_job.py /app/scripts/eval_job.py

ARG GIT_SHA=unknown
ENV GIT_SHA=${GIT_SHA} PATH=/opt/venv/bin:${PATH} PYTHONPATH=/app/src ADK=/opt/venv/bin/adk
CMD ["python", "/app/scripts/eval_job.py"]
