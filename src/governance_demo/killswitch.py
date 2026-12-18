"""Operator kill switch for purchase-order writes (GOV-15).

One question, asked at every point that writes to Zoho: may we write right
now? An operator answers it, at runtime, without a deploy -- because during an
incident a deploy is slow, risky, and on Cloud Run would also discard the
UI's in-instance state.

Two ways to pause, checked in this order:
  1. WRITES_PAUSED=true in the environment: set at deploy time, survives
     restarts. Use it when the pause must outlive the running instance.
  2. A pause record in KILL_SWITCH_FILE (default runtime/writes_paused): set
     and cleared at runtime by scripts/kill_switch.py or the UI's operator
     endpoint. Instance-local on Cloud Run, so a new revision starts unpaused
     unless (1) is also set -- documented in docs/RELEASE.md.

Reads are never paused: an operator who stops writes still needs to see stock
and open orders. Pausing and resuming are audited (WRITES_PAUSED,
WRITES_RESUMED) and every refused write is audited (WRITE_REFUSED_PAUSED).
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .audit import record


def _path() -> Path:
    return Path(os.getenv("KILL_SWITCH_FILE", "runtime/writes_paused"))


def status() -> dict[str, Any]:
    if os.getenv("WRITES_PAUSED", "").strip().lower() in {"1", "true", "yes"}:
        return {"paused": True, "source": "environment", "reason": "WRITES_PAUSED is set at deploy time"}
    path = _path()
    if path.exists():
        try:
            state = json.loads(path.read_text() or "{}")
        except json.JSONDecodeError:
            state = {}
        # An unreadable pause record still pauses: failing open here would turn
        # a corrupted file into an unpaused system.
        return {"paused": True, "source": "runtime", **state}
    return {"paused": False}


def pause(by: str, reason: str) -> dict[str, Any]:
    if not reason.strip():
        raise ValueError("a pause needs a reason: the next operator has to know why")
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"by": by, "reason": reason.strip(), "at": int(time.time())}
    path.write_text(json.dumps(state))
    record("kill-switch", "WRITES_PAUSED", by=by, reason=state["reason"])
    return status()


def resume(by: str) -> dict[str, Any]:
    before = status()
    if before.get("source") == "environment":
        raise RuntimeError("paused by WRITES_PAUSED at deploy time; redeploy without it to resume")
    _path().unlink(missing_ok=True)
    if before["paused"]:
        record("kill-switch", "WRITES_RESUMED", by=by, paused_by=before.get("by"),
               paused_for_s=int(time.time()) - int(before.get("at", time.time())))
    return status()


class WritesPaused(Exception):
    """Raised at a write point while the switch is on. HTTP layers map it to 503."""

    def __init__(self, state: dict[str, Any]):
        super().__init__(f"Purchase-order writes are paused by an operator: {state.get('reason', 'no reason recorded')}")
        self.state = state


def guard(component: str, **context: Any) -> None:
    """Call immediately before any write. Raises WritesPaused, and audits it, while paused."""
    state = status()
    if state["paused"]:
        record(component, "WRITE_REFUSED_PAUSED", reason=state.get("reason"), **context)
        raise WritesPaused(state)
