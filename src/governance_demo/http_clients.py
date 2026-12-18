"""Shared HTTP clients: one per process (sync) and one per event loop (async).

Creating an httpx client builds a TLS context even for plain-HTTP traffic. That
costs about 13 ms of CPU, rising past 100 ms per creation when 20 threads
contend for it. Every hop used to create one per request, so under load the
services spent their time building clients: the load test showed throughput
*falling* as concurrency rose (3.1 req/s at 1 client, 1.4 req/s at 20). One
long-lived client per process also reuses connections.
"""
from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx

_sync: httpx.Client | None = None
_sync_lock = threading.Lock()
_async: dict[int, httpx.AsyncClient] = {}

# Generous pool: every service fans out to several others per request.
_LIMITS = httpx.Limits(max_connections=200, max_keepalive_connections=50)


def sync_client() -> httpx.Client:
    global _sync
    if _sync is None:
        with _sync_lock:
            if _sync is None:
                _sync = httpx.Client(timeout=15, limits=_LIMITS)
    return _sync


def _async_client() -> httpx.AsyncClient:
    # An AsyncClient belongs to the event loop that created it; tests start new
    # loops, so cache per loop rather than per process.
    loop_id = id(asyncio.get_running_loop())
    client = _async.get(loop_id)
    if client is None or client.is_closed:
        client = _async[loop_id] = httpx.AsyncClient(timeout=20, trust_env=False, limits=_LIMITS)
    return client


@asynccontextmanager
async def shared_async_client() -> AsyncIterator[httpx.AsyncClient]:
    """Drop-in for `async with httpx.AsyncClient(...) as client:` that does not
    create (or close) a client per request."""
    yield _async_client()
