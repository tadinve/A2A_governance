"""Optimize: agents cache their own credential tokens, never a human's."""
from __future__ import annotations

import inspect

import pytest

from governance_demo import agent_a_app, agent_b_app, token_cache


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.delenv("AGENT_TOKEN_CACHE", raising=False)
    token_cache.clear()
    yield
    token_cache.clear()


def test_a_cached_token_is_reused_until_near_expiry(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(token_cache.time, "time", lambda: now[0])
    token_cache.put("inventory-agent", "sts", "token.exchange", "t1", 300)
    assert token_cache.get("inventory-agent", "sts", "token.exchange") == "t1"
    now[0] += 300 - token_cache.REFRESH_MARGIN_S + 1     # inside the refresh margin
    assert token_cache.get("inventory-agent", "sts", "token.exchange") is None


def test_tokens_are_cached_per_agent_audience_and_scope():
    token_cache.put("inventory-agent", "sts", "token.exchange", "a", 300)
    assert token_cache.get("procurement-agent", "sts", "token.exchange") is None
    assert token_cache.get("inventory-agent", "registry", "registry.read") is None


def test_the_cache_can_be_switched_off_for_measurement(monkeypatch):
    monkeypatch.setenv("AGENT_TOKEN_CACHE", "off")
    token_cache.put("inventory-agent", "sts", "token.exchange", "a", 300)
    assert token_cache.get("inventory-agent", "sts", "token.exchange") is None


def test_no_token_carrying_a_human_subject_is_ever_cached():
    """Only client_credentials results go into the cache; delegated tokens are per request."""
    for module in (agent_a_app, agent_b_app):
        source = inspect.getsource(module)
        for call in source.split("token_cache.put(")[1:]:
            args = call.split(")")[0]
            assert "subject_token" not in args and "delegated" not in args, module.__name__
        assert "client_credentials" in source
