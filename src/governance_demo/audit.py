from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .settings import EVIDENCE_DIR, ensure_directories


# Never let an audit line carry credential-shaped values, wherever it is written.
_REDACT_KEYS = {"token", "access_token", "authorization", "client_secret",
                "refresh_token", "password", "url", "endpoint", "api_key"}


def _safe(details: dict[str, Any]) -> dict[str, Any]:
    return {k: ("<redacted>" if k.lower() in _REDACT_KEYS else v)
            for k, v in details.items()}


# Refusals and failures are what an operator alerts on, so they are logged at
# WARNING: a log-based metric or alert can then filter on severity alone.
_WARNING_SUFFIXES = ("_DENIED", "_REJECTED", "_BLOCKED", "_FAILED", "_PAUSED")

_URL = re.compile(r"https?://\S+")


def scrub_urls(text: str) -> str:
    """Replace URLs in free text. Connector URLs here are credentials (Secret
    Manager holds them), and exception messages often quote the URL called."""
    return _URL.sub("<url>", text)


def severity(event: str) -> str:
    return "WARNING" if event.endswith(_WARNING_SUFFIXES) else "INFO"


def _trace_context() -> dict[str, str]:
    """The current span's ids, so an audit line joins the trace that caused it
    (GOV-17). Empty outside a span: an audit record never fails for tracing."""
    try:
        from opentelemetry import trace

        context = trace.get_current_span().get_span_context()
        if context.is_valid:
            return {"trace_id": f"{context.trace_id:032x}", "span_id": f"{context.span_id:016x}"}
    except Exception:
        pass
    return {}


def record(component: str, event: str, **details: Any) -> None:
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "component": component,
        "event": event,
        **_safe(details),
        **_trace_context(),
    }

    # stdout first: on Cloud Run this is the only durable destination, since the
    # container filesystem is ephemeral. Structured so Cloud Logging parses it,
    # including the special trace fields that link the entry to Cloud Trace.
    line: dict[str, Any] = {"severity": severity(event), "message": f"{component} {event}",
                            "audit": entry}
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
    if project and "trace_id" in entry:
        line["logging.googleapis.com/trace"] = f"projects/{project}/traces/{entry['trace_id']}"
        line["logging.googleapis.com/spanId"] = entry["span_id"]
    try:
        print(json.dumps(line, sort_keys=True), file=sys.stdout, flush=True)
    except Exception:
        pass

    # The local demo reads evidence/audit.jsonl, so keep writing it when we can.
    try:
        ensure_directories()
        path = Path(EVIDENCE_DIR) / "audit.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError:
        pass

