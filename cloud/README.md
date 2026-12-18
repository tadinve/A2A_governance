# Real Google Cloud Agent Identity Extension

This optional extension creates a billable Agent Runtime deployment. It demonstrates the piece that cannot be reproduced off-cloud: a system-attested, lifecycle-bound Google Cloud Agent Identity.

## Prerequisites

- Google Cloud project with billing
- `gcloud` authenticated and Application Default Credentials configured
- permission to enable APIs, deploy Agent Runtime, create its staging resources, and change IAM if you run the grant step
- a supported Agent Runtime region

## Deploy

```bash
export GOOGLE_CLOUD_PROJECT="YOUR_PROJECT_ID"
export GOOGLE_CLOUD_LOCATION="us-central1"
gcloud auth application-default login
bash cloud/deploy_identity_agent.sh
```

The checked-in `identity_agent/.agent_engine_config.json` contains:

```json
{ "identity_type": "AGENT_IDENTITY" }
```

ADK reads that file during `adk deploy`. The `--otel_to_cloud` flag sends deployed-runtime telemetry to Cloud Trace.

## Show the identity

```bash
~/venv/a2agov-cloud/bin/python cloud/show_identities.py
```

You can also open Agent Platform -> Deployments -> **Agent Identity Demo** -> **Identity**. The value is a principal URI similar to:

```text
principal://agents.global.project-PROJECT_NUMBER.system.id.goog/resources/aiplatform/projects/PROJECT_NUMBER/locations/us-central1/reasoningEngines/AGENT_ENGINE_ID
```

For organization-owned projects, the trust domain uses `org-ORGANIZATION_ID` instead of `project-PROJECT_NUMBER`.

## Show authentication versus authorization

Deployment creates and authenticates the identity, but that does not grant it arbitrary access. Copy the exact effective identity printed above and grant one demonstrative role:

```bash
bash cloud/grant_role.sh \
  'principal://COPY_THE_EXACT_EFFECTIVE_IDENTITY' \
  roles/browser
```

Now inspect IAM's **View by principals** or the resource policy. The agent principal appears because it is a member of a policy binding. It does not become a service account and should not be searched for as one.

For a production resource, replace `roles/browser` with the narrowest resource-level role. Useful operating roles commonly include `roles/serviceusage.serviceUsageConsumer`, `roles/aiplatform.expressUser`, and resource-specific viewer/user roles.

## Demonstrate it live

1. Open the deployment's **Identity** tab and copy the effective identity.
2. Open **IAM** and show that identity only where a binding exists.
3. Open **Playground**, ask: `Who are you and how do you get authorized?`
4. Open **Traces** or Trace Explorer and show the deployed invocation.
5. Contrast **Sessions**: a local `adk web` session is not a session of this deployment. Invoke the deployed Playground to populate deployed sessions.

## A2A continuation

[DEPLOYED_AGENTS.md](DEPLOYED_AGENTS.md) takes this further: it deploys **both** Inventory Agent and Procurement Agent as separate Agent Runtime instances, each with its own Agent Identity, and has Inventory Agent call Procurement Agent using that identity. The first call returns 403 until you grant an IAM role, which makes the authentication-versus-authorization distinction concrete.

`bash cloud/deploy_agents.sh` deploys both. For the `RemoteA2aAgent` variant, follow Google's current [A2A Agent Runtime codelab](https://codelabs.developers.google.com/adk-a2a-agent-runtime). The authorization rule is the same: the caller's ADC becomes its Agent Identity inside Agent Runtime, and IAM on the target decides whether that principal may invoke it.

## Agent Gateway (real, Google-managed)

Distinct from `src/governance_demo/gateway_app.py`, which is the local FastAPI
simulation of the same pattern and is not a Google product. Three separate
commands, because only the first one is inert:

```bash
bash cloud/setup_agent_gateway.sh          # provision; binds nothing
python3 cloud/verify_agent_gateway.py --pre-bind
python3 cloud/gateway_destinations.py --list

bash cloud/bind_agents_to_gateway.sh       # reroutes all agent egress
python3 cloud/verify_agent_gateway.py --post-bind
python3 cloud/verify_cloud.py              # the demo must still pass

python3 cloud/verify_agent_gateway.py --observed   # what egress really happened
bash cloud/configure_gateway_enforcement.sh        # fail closed; last
```

`deploy_to_gcp.sh --with-agent-gateway` performs the provisioning step only.
Binding is reversible with `--unbind`; enforcement with `--revert`.

## Cleanup

Delete only the deployment created by this lab from Agent Platform -> Deployments. If you granted a role, remove that exact IAM binding. The package does not automate deletion so it cannot accidentally remove another workshop deployment.

If an Agent Gateway was provisioned, unbind the agents first
(`bash cloud/bind_agents_to_gateway.sh --unbind`) and only then delete the
gateway, the authorization policy, and the authorization extension. Deleting a
gateway that agents are still bound to leaves them pointing at a resource that
no longer exists.

## Current authoritative references

- [Use Agent Identity with Agent Runtime](https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/runtime/agent-identity)
- [Agent Identity overview](https://docs.cloud.google.com/gemini-enterprise-agent-platform/govern/agent-identity-overview)
- [A2A on Agent Runtime codelab](https://codelabs.developers.google.com/adk-a2a-agent-runtime)
- [Agent Gateway overview](https://docs.cloud.google.com/gemini-enterprise-agent-platform/govern/gateways/agent-gateway-overview)
- [Route Agent Runtime traffic through Agent Gateway](https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/runtime/agent-gateway-runtime-deploy)
- [Agent Gateway egress codelab](https://codelabs.developers.google.com/agw-cuj-arun-egress-gmcp)

## Cost: what bills while idle, and the reaper

**Rule: nothing we deploy keeps an instance running while idle.** Every Cloud Run service and Agent Runtime deployment scales to zero by default; a warm instance is an explicit, temporary choice for a live demo. The reaper is the second line of defence: it removes the deployments anyway.

| Resource | Idle cost | Reaper |
|---|---|---|
| Agent Runtime deployments (Inventory, Procurement, Procurement A2A) | None by default now: `min_instances: 0` (Agent Runtime's own default is 1, billed while idle). `AGENT_MIN_INSTANCES=1` for a warm demo | **Deleted** |
| Cloud Run `a2a-inventory-ui` | None by default now: `--min-instances 0`. Pending approvals are lost when the idle instance stops; `UI_MIN_INSTANCES=1` for a demo | **Deleted** |
| Cloud Run `a2a-auth-broker` | ~None (scales to zero) | Deleted (redeploy recreates it) |
| Cloud Run jobs + Cloud Scheduler (evaluation, reaper) | Per run only; nightly eval makes a few model calls | Kept |
| KMS key, Secret Manager, Artifact Registry images, BigQuery, sinks, metrics, alerts, dashboard | Cents per month | Kept (a redeploy needs the key and secrets) |

`cloud/deploy_reaper.sh --apply` deploys Cloud Run Job `a2a-reaper`, run by Cloud Scheduler at the top of every even hour (Pacific). It deletes only what this repo deploys (agents by display name, services named `a2a-*`), skips anything changed in the last 30 minutes, and leaves the lab's own infrastructure alone. Redeploy with `bash deploy_to_gcp.sh`; it recreates whatever is missing. For a long session: `gcloud scheduler jobs pause a2a-reaper --location us-central1` (then `resume`).

## State: Firestore, never the instance

Design rule: nothing we run on Cloud Run or Agent Runtime keeps state that must outlive a request. Firestore holds it, because it bills per operation and storage with no idle compute (free tier: 50,000 reads, 20,000 writes and 20,000 deletes a day, 1 GiB stored, for one database per project). Cloud SQL, AlloyDB, Spanner and Memorystore are ruled out: they bill while idle.

| Collection | Written by | What |
|---|---|---|
| `ui_runs`, `ui_drafts`, `ui_approvals`, `ui_submissions`, `ui_activity` | Purchasing UI (`src/inventory_ui/store_firestore.py`) | Runs, drafts, one decision per draft version, one submission per key, the activity log |
| `ops/writes_paused` | Kill switch (`src/governance_demo/killswitch.py`) | The operator's pause; unreadable means paused |
| `operation_claims` | A2A Procurement Agent (`governance._operation_claims`) | One claim per operation before the Zoho create: closes the race where two identical requests both create |

`cloud/ensure_firestore.sh` creates the database once (Native mode, in the deployment region; PITR and backups left off). The reaper does not delete it: storage costs cents and the data should outlive a redeploy.
