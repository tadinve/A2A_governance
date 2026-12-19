# Architecture: the secured purchasing system

This document shows the **Book 3 target**: the purchasing agents that run today, plus Agent Gateway, Model Armor and Sensitive Data Protection (DLP). Components that Book 3 adds are marked **Book 3**. Everything else runs today.

The plan behind it builds content security first (Model Armor and DLP) and the gateway second. Each step is closed by an acceptance test, not by the existence of a script or a resource.

## Components and flow

```mermaid
flowchart LR
    subgraph People["People"]
        REQ["Requester"]
        APR["Approver<br/>(a different person)"]
    end

    subgraph GCP["Google Cloud project · us-central1"]
        subgraph CR["Cloud Run"]
            UI["Purchasing UI<br/>approval queue · exact-draft hash"]
        end
        IGW["Client-to-Agent gateway<br/>ingress · Model Armor<br/>(Book 3)"]
        subgraph AR["Agent Runtime · one Agent Identity each"]
            INV["Inventory Agent"]
            PROC["Procurement Agent (A2A)"]
        end
        EGW["Agent-to-Anywhere gateway<br/>egress · registered destinations<br/>Model Armor on A2A and MCP<br/>(Book 3)"]
        subgraph SVC["Google services the agents call"]
            GEM["Gemini 2.5 Flash<br/>generateContent<br/>Model Armor per call (Book 3)"]
            BRK["Auth Broker + Cloud KMS<br/>delegated tokens"]
            SM["Secret Manager<br/>Zoho MCP URLs"]
            FS["Firestore<br/>approvals · operation claims · kill switch"]
        end
        subgraph SEC["Security and evidence services"]
            MA["Model Armor (Book 3)"]
            DLP["Sensitive Data Protection (Book 3)"]
            ID["Agent Identity · IAM · Agent Registry"]
            OBS["Logging · Trace · Monitoring · BigQuery"]
        end
    end

    subgraph ZOHO["Zoho (SaaS) · WidgetWare org"]
        INVR["InvRead MCP<br/>read-only"]
        PW["ProcureWrite MCP<br/>draft and submit only"]
        ZI["Zoho Inventory<br/>a human issues the PO"]
    end

    REQ -->|"1"| UI
    UI -->|"2 streamQuery"| IGW --> INV
    INV --> EGW
    EGW -->|"3"| GEM
    EGW -->|"4 tools/call"| INVR
    EGW -->|"5"| BRK
    EGW --> SM
    EGW -->|"6 A2A message:send"| PROC
    PROC --> EGW
    EGW -->|"7 draft PO"| PW
    EGW --> FS
    APR -->|"8 approve exact draft"| UI
    INVR --> ZI
    PW -->|"9"| ZI

    GEM -.->|"sanitize"| MA
    MA -.->|"DLP templates"| DLP
    INV -.-> OBS
    PROC -.-> OBS

    classDef book3 stroke:#1a73e8,stroke-width:3px,stroke-dasharray:6 4
    class IGW,EGW,MA,DLP book3
```

Solid arrows carry traffic; dashed arrows are the control plane and evidence. A blue dashed border marks a Book 3 addition.

## How one purchase flows

1. The requester signs in to the Purchasing UI and asks for a reorder.
2. The UI calls the Inventory Agent (ADK `streamQuery`) through the Client-to-Agent gateway. Model Armor screens the request and the reply.
3. The agent reasons with Gemini (`generateContent`). A Model Armor template set on the agent screens every prompt and response.
4. It reads stock through Zoho's InvRead MCP. Item text is untrusted, so the gateway and the agent both screen the tool result.
5. It gets a short-lived delegated token from the Auth Broker, signed with Cloud KMS.
6. It asks the Procurement Agent over A2A v1 (`message:send`). The gateway allows only registered destinations; Model Armor screens the message.
7. Procurement verifies the token and drafts the PO through ProcureWrite, with the quantity from the reorder plan and one operation claim in Firestore. A write that cannot be screened is refused.
8. A different person approves the exact draft in the Purchasing UI. The requester cannot approve their own order.
9. Only a human can issue the PO in Zoho. No agent has an approve, issue or send tool.

Every decision is recorded in Cloud Logging, Trace, Monitoring and BigQuery. Sensitive Data Protection removes sensitive data before anything is stored.

## Four layers of defence

| Layer | Control | What it protects | If the security service is unavailable |
|---|---|---|---|
| L1 | Agent Gateway, Agent Registry, IAM/IAP | Who may reach which destination | Not documented by Google; to be measured |
| L2 | Model Armor on Gemini (`model_armor_config` on each agent) | Every `generateContent` prompt and response | **Fails open:** Google documents that Gemini continues without screening |
| L3 | Application-level Model Armor and DLP | Paths L1 and L2 do not cover, and every write | Writes fail closed; reads follow an owner-set policy |
| L4 | Business authorization | Delegated scopes, exact-order hash, requester ≠ approver, human issue in Zoho, kill switch | Independent of L1–L3. It must hold even if all three fail |

L2 fails open, so it is never the only control on a write. L4 is tested with L1–L3 both on and off.

## What the gateway inspects

Inline Model Armor on the gateway covers only some payloads ([Google's list](https://docs.cloud.google.com/model-armor/model-armor-agent-gateway-integration)). The table below follows the code. A cell marked "to be measured" stays a hypothesis until the logs show it.

| Path | Call site | Inspected by |
|---|---|---|
| UI → Inventory Agent | `src/inventory_ui/executor.py` (`streamQuery`) | Ingress gateway (Book 3); L2 as interim |
| Agents → Gemini | ADK `LlmAgent` | **Not the gateway.** L2 (Model Armor config on the agent) |
| Inventory → Procurement (A2A v1 HTTP+JSON) | `cloud/inventory_agent/agent.py` | Egress gateway (to be measured); delegation stays authoritative |
| Agents → Zoho MCP (`tools/call`) | `cloud/*/zoho_mcp.py` | Egress gateway (to be measured: Google excludes "Streamable HTTP/SSE for MCP") **and** L3 on the tool result |
| Agents → Secret Manager, KMS, Auth Broker, Trace | Google APIs | Destination allowlist and IAM; no content inspection |
| Logs, traces, eval exports | Cloud Logging, Trace, BigQuery | DLP de-identification before storage |

## Related files

- [`cloud/DEPLOYED_AGENTS.md`](../cloud/DEPLOYED_AGENTS.md): what is deployed today, and the gateway's provision, bind and enforce steps.
- [`cloud/README.md`](../cloud/README.md): deployment, cost and the reaper.
- [`docs/RELEASE.md`](RELEASE.md): the release runbook.
