"""Cloud Trace for the A2A Procurement Agent.

The ADK agents get their tracing from `adk deploy --otel_to_cloud`; the A2A
template has no equivalent, so without this the Inventory -> Procurement hop
shows the caller's side only and this agent's own work -- token verification,
the Auth Broker exchange, the Zoho MCP calls -- is invisible.

Activation follows the same switch the ADK agents use,
GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY=true, set at deploy time. Unset, this
is a no-op and the agent behaves exactly as before.

There is no model in this agent, so there are no prompts or token counts to
record: what it records is latency per step and the governance outcome.
"""
from __future__ import annotations

import os

SERVICE_NAME = "procurement-agent-a2a"
_configured = False


def enabled() -> bool:
    return os.getenv("GOOGLE_CLOUD_AGENT_ENGINE_ENABLE_TELEMETRY", "").strip().lower() == "true"


def configure() -> None:
    """Install a Cloud Trace exporter once. Never raises: tracing is not worth an outage."""
    global _configured
    if _configured or not enabled():
        return
    _configured = True
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
        from opentelemetry.instrumentation.requests import RequestsInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        # Respect a provider something else already installed rather than
        # replacing it; only the default proxy provider is ours to swap.
        if isinstance(trace.get_tracer_provider(), trace.ProxyTracerProvider):
            provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
            provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter()))
            trace.set_tracer_provider(provider)
        # Every outbound call this agent makes -- Auth Broker, Zoho MCP -- is `requests`.
        RequestsInstrumentor().instrument()
    except Exception as exc:  # noqa: BLE001
        print(f"[telemetry] Cloud Trace not configured: {type(exc).__name__}: {exc}")


def tracer():
    from opentelemetry import trace
    return trace.get_tracer(SERVICE_NAME)


def parent_context(context):
    """The caller's trace context, when the A2A request carried a traceparent header."""
    try:
        from opentelemetry.propagate import extract
        state = getattr(getattr(context, "call_context", None), "state", None) or {}
        headers = state.get("headers") or {}
        return extract({k.lower(): v for k, v in dict(headers).items()})
    except Exception:  # noqa: BLE001
        return None


def annotate(**attributes) -> None:
    """Record attributes on the current span, skipping empty values."""
    try:
        from opentelemetry import trace
        span = trace.get_current_span()
        for key, value in attributes.items():
            if value is not None and value != "":
                span.set_attribute(key, value if isinstance(value, (bool, int, float)) else str(value))
    except Exception:  # noqa: BLE001
        pass
