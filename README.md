# Agent Identity, A2A, MCP, and Zoho Governance Demo

This self-contained classroom demo shows a realistic procurement workflow:

1. a human asks **Inventory Agent** to check an item;
2. Inventory Agent uses a read-only MCP server to query the Zoho Inventory emulator;
3. low stock causes Inventory Agent to call **Procurement Agent** through A2A;
4. Procurement Agent uses a separate MCP server and OAuth client to create and submit a purchase-order draft;
5. a human reviews and approves the exact draft in a simulated Zoho UI;
6. Inventory Agent obtains final status through Procurement Agent.

The package needs Python 3.13, [uv](https://docs.astral.sh/uv/), Bash, and `curl`. Environments live under `~/venv` (`a2agov` for the demo, `a2agov-cloud` for deploy tooling), never as `.venv` in the repo; `source init.sh` in each terminal. It uses signed RS256 JWTs, RFC 8693-style token exchange, audience and scope checks, A2A-style JSON-RPC, MCP-style `tools/call`, Zoho-style OAuth refresh-token exchange, human session authentication, tamper-evident approval, idempotency, audit events, and OpenTelemetry spans. No cloud account, LLM, or external SaaS account is required.

## Five-minute demo

```bash
git clone git@github.com:tadinve/A2A_governance.git
cd A2A_governance
bash scripts/setup.sh      # uv sync into ~/venv/a2agov
source init.sh             # each new terminal
uv run pytest -q           # tests only
bash scripts/verify.sh     # tests + full local demo + evidence checks
```

Or run each stage:

```bash
bash scripts/start_local.sh
bash scripts/run_demo.sh
bash scripts/show_evidence.sh
bash scripts/stop_local.sh
```

Raw bearer credentials are never printed. The script also proves that direct calls, approval without a human session, and an agent-visible approval tool are denied.

## Components and ports

| Port | Component | Responsibility |
|---:|---|---|
| 8100 | Agent Registry | Agent discovery metadata |
| 8101 | Identity Broker/Auth Manager | Authenticates clients and decides which delegations are permitted |
| 8102 | Agent Gateway (local simulation) | Audience, actor, scope, route, and content enforcement. This is a local FastAPI model of the gateway pattern, not Google Cloud Agent Gateway -- see below |
| 8103 | Inventory Agent | Checks stock and orchestrates reorder |
| 8104 | Procurement Agent | Owns PO drafting and status capabilities |
| 8105 | Zoho Inventory MCP | Exposes only `get_inventory` |
| 8106 | Zoho Procurement MCP | Exposes create-draft and status tools; never approve |
| 8107 | Zoho Inventory Emulator | OAuth server, inventory/PO API, and human approval UI API |
| 8108 | Auth Broker | Holds the delegation signing key and is the only component that can sign |

Swagger UI is at `http://127.0.0.1:PORT/docs` while running.

### Two different things called "Agent Gateway"

They are not the same component and the difference is worth stating plainly,
because one is a teaching model and the other is a cloud control:

| | `src/governance_demo/gateway_app.py` (port 8102) | Google Cloud Agent Gateway |
|---|---|---|
| What it is | A local FastAPI service written for this demo | A Google-managed product |
| Enforced by | This repository's own code | Google Cloud infrastructure |
| Runs | Offline, on localhost, in unit tests | In a project, in front of real egress |
| Identity | `X-Gateway-Verified`, which is forgeable | Agent Identity, verified by IAP |
| Set up by | `scripts/start_local.sh` | `cloud/setup_agent_gateway.sh` |

The local one is kept because it is deterministic, needs no cloud account, and
makes the pattern testable. It is a simulation. Passing its tests is not
evidence that any Google-managed control is in force; that claim belongs to
`cloud/verify_agent_gateway.py`, which reads live cloud resources.

## Deploy to Google Cloud

One command rebuilds the whole thing in a bare project, which is what makes it
usable in an ephemeral lab:

```bash
UV_PROJECT_ENVIRONMENT="$HOME/venv/a2agov-cloud" uv sync --project cloud

bash deploy_to_gcp.sh YOUR_PROJECT_ID
bash deploy_to_gcp.sh YOUR_PROJECT_ID --skip-ui --skip-seed   # agents only
```

It creates the KMS signing key, deploys the Auth Broker and the three agents,
reads each agent's attested identity back out of the GEAP Agent Registry to
generate the broker's authorization config, redeploys the broker with it, and
puts the purchasing UI on Cloud Run. Nothing is pinned to a project: engine ids,
the organization id, the project number and the service URLs are all discovered.

Everything it resolves along the way -- project, region, the broker URL, the
KMS key name -- is written to `.env` at the repo root as it goes, so a run that
fails partway still leaves something useful, and a later session picks the same
project back up with:

```bash
source activate.sh   # loads .env and activates ~/venv/a2agov-cloud -- must be sourced
```

Then check that the governance still holds:

```bash
python3 cloud/verify_cloud.py          # denials only, writes nothing
python3 cloud/verify_cloud.py --write  # also proves a retry is idempotent
```

The project must sit under an **organization**, or Agent Runtime issues a
service account instead of an Agent Identity and the per-agent authorization
this demo is built on cannot work.

The UI is deployed `--no-allow-unauthenticated`, and Cloud Run does no
interactive browser sign-in, so reach it with
`gcloud run services proxy a2a-inventory-ui --region us-central1`. It keeps no
state on the instance: runs, drafts, approvals and the operator pause record are
in Firestore, so it scales to zero when idle and survives new revisions. Locally
the same store runs on SQLite. See [SECURITY_NOTES.md](SECURITY_NOTES.md).

## Read next

- [ARCHITECTURE.md](ARCHITECTURE.md): trust planes, sequence, and tokens
- [COMPONENTS.md](COMPONENTS.md): every component and proof point
- [DEMO_GUIDE.md](DEMO_GUIDE.md): presenter script
- [SECURITY_NOTES.md](SECURITY_NOTES.md): production mapping and caveats
- [ADK_WEB_AND_TRACES.md](ADK_WEB_AND_TRACES.md): sessions versus Cloud Trace
- [cloud/README.md](cloud/README.md): actual Google Cloud Agent Identity extension
- [cloud/DEPLOYED_AGENTS.md](cloud/DEPLOYED_AGENTS.md): deploy both agents to Agent Runtime with real identities

## Trace export

JSONL traces are always written locally. To additionally export to Google Cloud Trace:

```bash
export GOOGLE_CLOUD_PROJECT="YOUR_PROJECT_ID"
export TRACE_EXPORTER=gcp
bash scripts/start_local.sh
```

Local `adk web` sessions do not automatically appear under a deployed Agent Engine's Sessions tab. OpenTelemetry spans can still appear in Trace Explorer when the process exports them.
