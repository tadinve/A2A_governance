#!/usr/bin/env python3
"""Deploy Procurement Agent as a genuine A2A agent on Agent Runtime.

Unlike `adk deploy agent_engine`, this creates an A2aAgent, which exposes the
A2A protocol operations (on_message_send, on_get_task, ...) rather than the
ordinary stream_query surface.
"""
from __future__ import annotations

import os
import sys

import vertexai

DISPLAY_NAME = "Procurement Agent (A2A)"
REQUIREMENTS = [
    "google-cloud-aiplatform[adk,agent_engines]",
    "a2a-sdk[http-server]",
    "PyJWT>=2.8",
    "cryptography>=42",
    "google-cloud-secret-manager>=2.20",
    "requests>=2.31",
    "google-cloud-kms>=3.0",
    # Operation claims (governance._operation_claims): state goes to Firestore.
    "google-cloud-firestore>=2.19",
    # Cloud Trace for this agent -- see procurement_a2a/telemetry.py.
    "opentelemetry-sdk",
    "opentelemetry-exporter-gcp-trace",
    "opentelemetry-instrumentation-requests",
]


def main() -> int:
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
    bucket = os.environ.get("STAGING_BUCKET", f"gs://{project}-a2a-staging")

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from procurement_a2a import build_agent

    client = vertexai.Client(project=project, location=location)

    existing = next((a for a in client.agent_engines.list()
                     if getattr(a.api_resource, "display_name", None) == DISPLAY_NAME), None)

    # Agent Runtime rejects a reasoningEngine create/update outright if any
    # declared env var carries an empty string: "Required field is not set" on
    # that variable's index, with no indication of which name it was. So the
    # required ones are checked explicitly here, and the optional ones are
    # left out of the dict entirely rather than sent empty -- omitting
    # ZOHO_ORGANIZATION_ID lets governance.py auto-discover it from Zoho
    # (the code path it already has for exactly this case), which an empty
    # string sent instead would not trigger.
    required = {
        # Only the *public* key name. This agent verifies delegation tokens
        # with roles/cloudkms.publicKeyViewer and cannot sign: the private
        # half is non-exportable and only the Auth Broker may invoke it.
        "KMS_SIGNING_KEY": os.environ.get("KMS_SIGNING_KEY", ""),
        "AUTH_BROKER_URL": os.environ.get("AUTH_BROKER_URL", ""),
        # This agent reaches live Zoho through the MCP connectors, whose URLs
        # it reads from Secret Manager. That lookup needs the project id,
        # which Agent Runtime injects itself -- GOOGLE_CLOUD_PROJECT is a
        # reserved name and setting it here is rejected outright. (ADK
        # quietly strips it from a staged .env, which is why the Inventory
        # Agent appears to set it and does not.)
        "GOOGLE_CLOUD_LOCATION": location,
        "DEMO_SKU": os.environ.get("DEMO_SKU", "DEMO-WIDGET-A"),
        "ZOHO_REORDER_POLICY": (os.environ.get("ZOHO_REORDER_POLICY", "").strip()
                               or '{"DEMO-WIDGET-A":{"target_stock":100,"min_order_quantity":1}}'),
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        print(f"ERROR: {', '.join(missing)} must be set (non-empty) to deploy this "
              f"agent; Agent Runtime rejects an empty env var outright.", file=sys.stderr)
        return 2
    env_vars = dict(required)
    # The same switch `adk deploy --otel_to_cloud` sets on the ADK agents. The
    # A2A template does not read it; procurement_a2a/telemetry.py does.
    env_vars["GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY"] = "true"
    # GOV-15: deploy-time kill switch; WRITES_PAUSED=true bash cloud/... pauses writes.
    env_vars["WRITES_PAUSED"] = os.environ.get("WRITES_PAUSED", "false")
    # Claim each operation in Firestore before creating it in Zoho: closes the
    # race where two simultaneous identical requests both create an order.
    env_vars["OPERATION_CLAIMS"] = "firestore"
    optional_org_id = os.environ.get("ZOHO_ORGANIZATION_ID", "").strip()
    if optional_org_id:
        env_vars["ZOHO_ORGANIZATION_ID"] = optional_org_id
    # Opt-in, and only correct for an agent routed through the gateway: its TLS
    # inspection re-signs every outbound connection with a private root, which
    # a stock trust store rejects. An unbound agent has no proxy to trust and
    # keeps the default store. See gateway_trust.py.
    if os.environ.get("AGENT_GATEWAY_CA_TRUST", "").strip() == "1":
        env_vars["AGENT_GATEWAY_CA_TRUST"] = "1"

    config = dict(
        display_name=DISPLAY_NAME,
        description="Drafts governed purchase orders over the A2A protocol.",
        staging_bucket=bucket,
        requirements=REQUIREMENTS,
        extra_packages=["./procurement_a2a"],
        identity_type="AGENT_IDENTITY",
        env_vars=env_vars,
        # Agent Runtime keeps 1 instance running by default, billed while idle.
        # 0 scales to zero between requests: the first call after a quiet
        # spell is slower (cold start), and an idle lab costs nothing.
        min_instances=int(os.environ.get("AGENT_MIN_INSTANCES", "0")),
    )

    agent = build_agent()
    if existing:
        name = existing.api_resource.name
        print(f"Updating existing deployment: {name}")
        result = client.agent_engines.update(name=name, agent=agent, config=config)
    else:
        print("Creating a new A2A deployment...")
        result = client.agent_engines.create(agent=agent, config=config)

    resource = result.api_resource
    print(f"\nresource : {resource.name}")
    identity = getattr(getattr(resource, "spec", None), "effective_identity", None)
    print(f"identity : {identity or '(none - service account backed)'}")
    print(f"a2a url  : https://{location}-aiplatform.googleapis.com/v1beta1/{resource.name}/a2a")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
