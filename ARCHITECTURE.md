# Architecture

## Three independent identities

| Identity | Auth mechanism | Used for |
|---|---|---|
| Human requester | Human access token or UI session | Initiate request; may not decide their own order |
| Human approver | Zoho UI session or UI session with approver role | Approve or reject the exact PO draft requested by someone else |
| Inventory/Procurement Agent | Signed workload credential plus delegated JWT | A2A and MCP authorization |
| Zoho connector | OAuth client + refresh token -> access token | SaaS API access |

An Agent Identity does not replace Zoho OAuth, and neither proves human approval.

## Component view

```mermaid
flowchart TD
    U["Human"] --> IA["Inventory Agent"]
    IA --> C["Governance control plane"]
    C --> AB["Auth Broker"]
    AB --> K["Cloud KMS<br/>non-exportable key"]
    IA --> IM["Inventory MCP"]
    IA --> PA["Procurement Agent"]
    PA --> PM["Procurement MCP"]
    IM --> Z["Zoho emulator"]
    PM --> Z
    U --> Z
```

The control plane groups Registry, Identity Broker, and Gateway for readability. All A2A and MCP traffic passes through the Gateway.

The Auth Broker sits apart from that grouping on purpose. It is the only
component that can produce a signature, and the only one holding
`roles/cloudkms.signerVerifier` on the delegation key. The Identity Broker
decides *whether* a delegation is permitted; the Auth Broker decides whether it
will *sign* one, and re-checks its own minting policy before it does. Neither
alone can mint a token outside policy, and no agent can mint one at all.

## Authenticated business sequence

```mermaid
sequenceDiagram
    actor Human
    participant IA as Inventory Agent
    participant IM as Inventory MCP
    participant PA as Procurement Agent
    participant PM as Procurement MCP
    Human->>IA: Replenish SKU + human token
    IA->>IM: get_inventory + delegated token
    IM-->>IA: 27 on hand; threshold 50
    IA->>PA: A2A purchase.request + delegated token
    PA->>PM: create_purchase_order_draft
    PM-->>PA: PO-1001 pending approval
    PA-->>IA: A2A artifact + draft hash
    IA-->>Human: Review required
```

```mermaid
sequenceDiagram
    actor Approver
    participant Z as Zoho UI emulator
    participant IA as Inventory Agent
    participant PA as Procurement Agent
    participant PM as Procurement MCP
    Approver->>Z: Sign in and review PO-1001
    Approver->>Z: Approve exact draft hash
    Z-->>Approver: Approved
    Approver->>IA: Request final status
    IA->>PA: A2A purchase.status
    PA->>PM: get_purchase_order_status
    PM-->>IA: Approved
```

## Delegated token model

| Hop | `sub` | `aud` | Current `act` | Scope |
|---|---|---|---|---|
| Human -> Inventory Agent | `demo-user` | `inventory-agent` | — | `assistant.inventory` |
| Inventory Agent -> Inventory MCP | `demo-user` | `zoho-inventory-mcp` | `inventory-agent` | `inventory.read` |
| Inventory Agent -> Procurement Agent | `demo-user` | `procurement-agent` | `inventory-agent` | `purchase.request` |
| Procurement Agent -> Procurement MCP | `demo-user` | `zoho-procurement-mcp` | `procurement-agent` nested over `inventory-agent` | `purchaseorder.create` |

The MCP connector then exchanges its own dedicated Zoho refresh token for an opaque Zoho access token. The human/agent JWT is never forwarded to Zoho, and the Zoho token is never returned to an agent.

## Signing authority

| Capability | Auth Broker | Identity Broker | Agents |
|---|---|---|---|
| Hold delegation private key | never (KMS holds it) | no | no |
| Request a signature | yes | via the broker | via the broker |
| Read the public key | yes | yes | yes |
| Mint outside minting policy | no | no | no |

A compromised agent can request exactly the delegations policy already permits
it. It cannot forge others, because it has nothing to forge with.

## Authorization invariant

$$
\text{allowed call}=\text{registered target}\cap\text{authenticated actor}\cap\text{audience}\cap\text{route policy}\cap\text{scope}
$$

Approval adds a separate invariant: authenticated approver, pending state, exact draft-hash match, and an approver who is not the requester (separation of duties). The requester is taken from the verified delegation token by the Procurement MCP, never from agent-supplied arguments.

## Where the gateway sits

The invariant above is enforced in two places that must not be confused.

Locally, `src/governance_demo/gateway_app.py` (port 8102) evaluates it in this
project's own code. That is a simulation: deterministic, offline, unit-tested,
and trusting a forgeable `X-Gateway-Verified` header.

In the cloud, a Google-managed **Agent Gateway** in Agent-to-Anywhere mode can
evaluate the connectivity half of it as infrastructure. Each outbound call
carries the calling agent's Agent Identity, IAP checks
`iap.resources.egressViaIAP` against the registered destination, and the
decision happens before the request leaves Google's network:

```
Inventory Agent (Agent Identity)
        |  all outbound traffic, once bound
        v
  Agent Gateway  --(Agent Registry: which destinations exist)
        |        --(IAP: may this principal reach this one)
        v
  Zoho connector / Procurement A2A / Google APIs
```

This narrows the `registered target` and `authenticated actor` terms, and
nothing else. It does not carry a scope, so it does not replace the Auth
Broker's delegated token; it does not know what a draft hash is, so it does
not replace human approval. A call still has to satisfy every term that
applies to it:

| Term | Enforced by |
|---|---|
| registered target, authenticated actor | Agent Gateway + IAP (cloud), gateway_app.py (local) |
| audience, scope, actor chain | Auth Broker's KMS-signed delegation |
| route policy | delegation policy in each agent package |
| approval | human session bound to an exact draft hash |
