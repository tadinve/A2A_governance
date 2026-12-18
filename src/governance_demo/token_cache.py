"""Cache for an agent's *own* client-credentials tokens (Optimize).

Each purchase used to mint six agent-credential tokens: the agents' own
identity tokens for fixed audiences (the token exchange, the registry), each
valid for 300 s. Caching them until shortly before expiry is standard OAuth
client behaviour and halves the signing calls per purchase (12 -> 6).

What is deliberately NOT cached: anything carrying a human subject. Delegated
tokens are minted per request, so every action stays bound to the human who
asked and to that request's audience and scope.

Set AGENT_TOKEN_CACHE=off to disable (used to measure the difference).
"""
from __future__ import annotations

import os
import time

# Refresh this long before expiry so a token never expires in flight.
REFRESH_MARGIN_S = 30

_cache: dict[tuple[str, str, str], tuple[str, float]] = {}


def enabled() -> bool:
    return os.getenv("AGENT_TOKEN_CACHE", "on").strip().lower() not in {"off", "0", "false"}


def get(agent: str, audience: str, scope: str) -> str | None:
    if not enabled():
        return None
    hit = _cache.get((agent, audience, scope))
    if hit and hit[1] - REFRESH_MARGIN_S > time.time():
        return hit[0]
    return None


def put(agent: str, audience: str, scope: str, token: str, expires_in: int | float | None) -> None:
    if enabled():
        _cache[(agent, audience, scope)] = (token, time.time() + float(expires_in or 300))


def clear() -> None:
    _cache.clear()
