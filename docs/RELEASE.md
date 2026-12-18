# Release and rollback

Who may ship, what must be true before shipping, how a release is recorded, and how to undo it (GOV-14).

## 1. Path to production

```text
commit on main ──CI gate──▶ scripts/release_preflight.sh --tag ──▶ deploy from the tag ──▶ post-deploy checks
```

| Gate | What it proves | Where |
|---|---|---|
| CI `gate` job | 200+ tests, golden-dataset score 1.0, full local demo with refusals and metrics | `.github/workflows/ci.yml` |
| CI `cloud-config` job | Agent evalset is valid ADK; the stub agent builds; every shell script parses | same |
| Pull request review | A second person read the change; for `evals/golden/` changes, the Quality owner | **Not in use yet.** Work happens directly on `main` (owner decision, 2026-12-18) until a second contributor or a release branch is needed. Then: branch protection on `main`, requiring the `ci` checks and one approval. |
| Preflight | The exact commit being deployed is clean and passes every gate *now* | `scripts/release_preflight.sh` |
| Release record | Annotated tag `release-YYYYMMDD-<sha>` naming the gates, the CI result and the approver | `git show release-…` |

A model, prompt or tool change also needs the trajectory evaluation (`scripts/run_agent_eval.sh`), old and new model side by side, approved by the Quality owner (GOV-18).

## 2. Deploy

Deployment is a human step, never automatic:

```bash
source init.sh
RELEASE_APPROVER="Name" bash scripts/release_preflight.sh --tag
git push origin release-YYYYMMDD-<sha>
bash deploy_to_gcp.sh "$GOOGLE_CLOUD_PROJECT"
```

## 3. After deploying

1. Run `~/venv/a2agov-cloud/bin/python cloud/verify_cloud.py`. It checks the live IAM, identities and broker policy, not the source.
2. Watch the *A2A Governance - Operations* dashboard for 30 minutes. A refusal spike right after a deploy usually means configuration: a key, an audience or a URL.
3. Do one purchasing round trip in the UI: sign in as the requester and check stock, then sign in as the approver and approve.

## 4. Rollback

**Decide first, then act.** Roll back when the post-deploy checks fail, a CRITICAL alert fires, or the refusal-spike or 5xx alert fires and the cause isn't obvious within 15 minutes. The AgentOps owner decides. Rolling back is always allowed; debugging forward in production isn't.

| Component | How it is deployed | How to roll back | Caveat |
|---|---|---|---|
| Purchasing UI (Cloud Run `a2a-inventory-ui`) | New revision per image; the tag is a digest of the source | `gcloud run revisions list --service a2a-inventory-ui --region $GOOGLE_CLOUD_LOCATION`, then `gcloud run services update-traffic a2a-inventory-ui --region $GOOGLE_CLOUD_LOCATION --to-revisions PREVIOUS=100` | UI state (runs, drafts, approvals, submission claims, pause record) is in Firestore, so a rollback keeps pending approvals. Check that the old revision's code reads the same Firestore record shapes (`tests/test_store_contract.py`). |
| Auth Broker (Cloud Run `a2a-auth-broker`) | Same | Same command, service `a2a-auth-broker` | The signing key is in KMS, so a rollback doesn't change keys. |
| Agents (Agent Engine) | `deploy_agents.sh` and `deploy_a2a.py` **update the engines in place**; there are no revisions to switch | Check out the previous release tag and redeploy: `git checkout release-…-<prev>` then `bash deploy_to_gcp.sh "$GOOGLE_CLOUD_PROJECT"` | Slower (minutes per agent). Snapshot the engines first if unsure (`cloud/rollback/pre_kms_cutover.json` shows the format). |
| Observability (`cloud/observability/`) | `setup_observability.sh --apply` | Re-run it from the previous tag with `--replace` | Alert history is kept. |

**Never roll back by hand-editing production.** Every rollback is a deploy of a known, tagged, previously gated state.

## 5. Kill switch (GOV-15)

Stop every purchase-order write without a deploy. Reads, stock checks and rejections continue; approvals are refused with HTTP 503 and drafts wait.

| Where | How to pause | Takes effect |
|---|---|---|
| Deployed UI (the cloud approval point) | Sign in as an `agentops.operator`; `POST /api/operations/writes/pause` with a reason | Immediately |
| Local demo | `uv run python scripts/kill_switch.py pause --by NAME --reason WHY` | Immediately |
| Agents on Agent Engine, and anything that must stay paused across restarts | Redeploy with `WRITES_PAUSED=true` (the deploy scripts pass it through) | Minutes (agents update in place) |

Every pause, resume and refused write is audited, and the *writes paused* alert fires on every pause, so a pause is never silent or forgotten. An operator can pause; only an approver can approve. These are different powers held by different roles.

**Caveat:** the UI's runtime pause record lives in the instance. A new revision starts unpaused unless `WRITES_PAUSED=true` is set at deploy time. During an incident, pause both ways.

## 6. Known gaps

- **No branch protection; work is directly on `main`.** CI runs on every push, but a failing run does not block it. The gate is advisory until a pull-request flow and branch protection are turned on.
- **Agent Engine has no traffic splitting,** so there's no canary for the agents. A canary would mean deploying a second engine and routing a share of A2A calls to it (Chapter 6).
- **No multi-instance test for the UI yet.** Its state is in Firestore (design rule: no state inside compute), so more than one instance is safe in principle; `max-instances` stays 1 until a test proves it. The Firestore code path itself is first exercised against real Firestore in the lab; locally it is tested through an in-memory store with the same semantics.

## 7. Owner decisions (2026-12-18)

These are accepted risks for a demo system, not production defaults.

| Rule | Decision | Why | What production would do |
|---|---|---|---|
| GOV-12, prompts in telemetry | Keep `CAPTURE_PROMPTS=true`. Prompts, responses and Zoho data go into Cloud Trace. | The demo shows the prompts in Cloud Trace. The data is test data. | Default off; opt in for a debugging session; set an owner and retention for trace data. |
| GOV-21, quantity on a drafted order | No cap. Procurement accepts the quantity the agent passes; the human approver is the only check. | Test system. The approver reviews the exact quantity and total before anything is approved. | Cap at the reorder plan or a per-SKU policy limit, and refuse anything above it unless a human set it. |
