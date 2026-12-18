"""Operator kill switch for purchase-order writes (GOV-15).

One question, asked at every point that writes to Zoho: may we write right
now? An operator answers it, at runtime, without a deploy -- because during an
incident a deploy is slow, risky, and on Cloud Run would also discard the
UI's in-instance state.

Two ways to pause, checked in this order:
  1. WRITES_PAUSED=true in the environment: set at deploy time, survives
     restarts. Use it when the pause must outlive the running instance.
  2. A pause record, set and cleared at runtime by scripts/kill_switch.py or
     the UI's operator endpoint. Where it lives is KILL_SWITCH_STORE:
       * ``firestore`` (Cloud Run): document ops/writes_paused. Design rule, no
         state inside compute: a file on the instance would vanish when the UI
         scales to zero, silently resuming writes nobody decided to resume.
         If Firestore cannot be read, writes count as paused (fail closed).
       * ``file`` (default, local): KILL_SWITCH_FILE, default runtime/writes_paused.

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


def _in_firestore() -> bool:
    return os.getenv("KILL_SWITCH_STORE", "file").strip().lower() == "firestore"


_DOC = ("ops", "writes_paused")


def _read_record() -> dict[str, Any] | None:
    """The runtime pause record, or None when there is none. Raises if it
    cannot be read -- the caller decides that unknown means paused."""
    if _in_firestore():
        from . import docstore
        return docstore.shared().get(*_DOC)
    path = _path()
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text() or "{}")
    except json.JSONDecodeError:
        return {}


def status() -> dict[str, Any]:
    if os.getenv("WRITES_PAUSED", "").strip().lower() in {"1", "true", "yes"}:
        return {"paused": True, "source": "environment", "reason": "WRITES_PAUSED is set at deploy time"}
    try:
        state = _read_record()
    except Exception as exc:  # noqa: BLE001 - unknown is not "not paused"
        # Failing open here would turn an outage of the pause store into an
        # unpaused system. A corrupted or unreadable record pauses too.
        return {"paused": True, "source": "unknown",
                "reason": f"pause record unreadable ({type(exc).__name__}); failing closed"}
    if state is not None:
        return {"paused": True, "source": "runtime", **state}
    return {"paused": False}


def pause(by: str, reason: str) -> dict[str, Any]:
    if not reason.strip():
        raise ValueError("a pause needs a reason: the next operator has to know why")
    state = {"by": by, "reason": reason.strip(), "at": int(time.time())}
    if _in_firestore():
        from . import docstore
        docstore.shared().set(*_DOC, state)
    else:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state))
    record("kill-switch", "WRITES_PAUSED", by=by, reason=state["reason"])
    return status()


def resume(by: str) -> dict[str, Any]:
    before = status()
    if before.get("source") == "environment":
        raise RuntimeError("paused by WRITES_PAUSED at deploy time; redeploy without it to resume")
    if _in_firestore():
        from . import docstore
        docstore.shared().delete(*_DOC)
    else:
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
