"""Deploy: the release gate runs the same checks a developer does, and nothing deploys by itself."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text()


def test_ci_runs_every_gate():
    for command in ("uv sync --frozen", "pytest -q", "scripts/run_offline_eval.py", "scripts/verify.sh"):
        assert command in CI, command


def test_ci_never_deploys():
    """Deploying is a human step. CI may syntax-check deploy scripts (bash -n), never run them."""
    for command in ("bash deploy_to_gcp", "./deploy_to_gcp", "bash cloud/deploy", "gcloud run deploy",
                    "adk deploy", "agent_engines.create", "agent_engines.update", "--apply"):
        assert command not in CI, command


def test_ci_keeps_environments_out_of_the_repository():
    assert "UV_PROJECT_ENVIRONMENT: /home/runner/venv/a2agov" in CI


def test_the_preflight_refuses_dirty_trees_and_never_deploys():
    script = (ROOT / "scripts" / "release_preflight.sh").read_text()
    subprocess.run(["bash", "-n", str(ROOT / "scripts" / "release_preflight.sh")], check=True)
    assert "uncommitted changes" in script
    assert "RELEASE_APPROVER" in script
    assert "deploy_to_gcp.sh \"" not in script.replace("bash deploy_to_gcp.sh <project>", "")


def test_the_rollback_runbook_covers_every_deployed_component():
    runbook = (ROOT / "docs" / "RELEASE.md").read_text()
    for component in ("a2a-inventory-ui", "a2a-auth-broker", "Agent Engine", "observability"):
        assert component in runbook, component
