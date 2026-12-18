"""Scale: the fixes the load test led to stay fixed.

1. One HTTP client per process (per event loop for async). A client per request
   cost ~13 ms of CPU each and made throughput fall as concurrency rose.
2. The local procurement agent derives its idempotency key from the purchase
   intent, the same way the cloud agents do, so a retried /ask is a replay.
"""
from __future__ import annotations

import asyncio
import inspect
import re
from pathlib import Path

from governance_demo import agent_b_app, golden, http_clients

ROOT = Path(__file__).resolve().parents[1]


def test_the_sync_client_is_shared():
    assert http_clients.sync_client() is http_clients.sync_client()


def test_the_async_client_is_shared_within_one_event_loop():
    async def twice():
        async with http_clients.shared_async_client() as a, http_clients.shared_async_client() as b:
            return a is b and not a.is_closed

    assert asyncio.run(twice())


def test_no_service_creates_an_http_client_per_request():
    for path in (ROOT / "src").rglob("*.py"):
        if path.name == "http_clients.py":
            continue
        text = path.read_text()
        assert not re.search(r"httpx\.AsyncClient\(", text), f"{path.name}: use shared_async_client()"
        assert not re.search(r"httpx\.(get|post)\(", text) or path.name == "auth_broker_app.py", \
            f"{path.name}: use sync_client()"


def test_local_and_cloud_agents_derive_the_same_operation_id():
    cloud = golden.governance_module().operation_id
    for args in (("demo-user", "intent-1", "CK-GPU-42", 73), ("demo-user", "intent-1", "ck-gpu-42", 73),
                 ("someone", "intent-2", "DEMO-WIDGET-A", 5)):
        assert agent_b_app.operation_id(*args) == cloud(*args)


def test_the_local_procurement_agent_never_keys_on_the_per_attempt_request_id():
    source = inspect.getsource(agent_b_app)
    assert '"idempotency_key": metadata["request_id"]' not in source


def test_the_local_procurement_agent_refuses_a_write_without_an_intent():
    source = inspect.getsource(agent_b_app)
    assert 'metadata.get("intent_id")' in source
    assert "create_po requires an intent_id" in source


def test_the_local_inventory_agent_passes_the_callers_idempotency_key_as_the_intent():
    from governance_demo import agent_a_app
    source = inspect.getsource(agent_a_app)
    assert "idempotency_key: str | None = Header(None)" in source
    assert '"intent_id": intent_id' in source
