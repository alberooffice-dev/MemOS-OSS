"""Isolated tests for `AgentApiClient`. No network — the opener is a fake.

Imports only the plugin package and the standard library; deliberately does not
import `memos`, so this suite is independent of the server's import chain.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error

from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memos_server_provider.client import AgentApiClient, MemosError


KEY = "krlk_" + "a" * 64


class FakeResponse(io.BytesIO):
    """Context-manager response with the surface `client.request` uses."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def make_client(handler, **kw):
    """Client whose opener records requests and returns `handler`'s result."""
    calls = []

    def opener(req, timeout=None):
        calls.append(
            {
                "url": req.full_url,
                "method": req.get_method(),
                "headers": {k.lower(): v for k, v in req.headers.items()},
                "body": json.loads(req.data.decode()) if req.data else None,
                "timeout": timeout,
            }
        )
        result = handler(len(calls))
        if isinstance(result, Exception):
            raise result
        return FakeResponse(json.dumps(result).encode())

    client = AgentApiClient("http://memos.test:8001", KEY, opener=opener, **kw)
    client.calls = calls
    return client


# ─── URL and headers ────────────────────────────────────────────────────────


def test_search_posts_to_agent_search():
    c = make_client(lambda _n: {"code": 200, "data": {}})
    c.search({"query": "q"})
    assert c.calls[0]["url"] == "http://memos.test:8001/agent/search"
    assert c.calls[0]["method"] == "POST"
    assert c.calls[0]["body"] == {"query": "q"}


def test_whoami_is_a_get_with_no_body():
    c = make_client(lambda _n: {"principal": "hermes-main"})
    assert c.whoami()["principal"] == "hermes-main"
    assert c.calls[0]["method"] == "GET"
    assert c.calls[0]["body"] is None


def test_auth_header_is_bearer():
    c = make_client(lambda _n: {})
    c.whoami()
    assert c.calls[0]["headers"]["authorization"] == f"Bearer {KEY}"


def test_trailing_slash_does_not_double_up():
    c = AgentApiClient("http://memos.test:8001/", KEY, opener=lambda *a, **k: FakeResponse(b"{}"))
    assert c.base_url == "http://memos.test:8001"


def test_timeout_is_passed_through():
    c = make_client(lambda _n: {}, timeout=0.5)
    c.whoami()
    assert c.calls[0]["timeout"] == 0.5


def test_skills_sends_the_cube_id():
    c = make_client(lambda _n: {"data": {}})
    c.skills("shared:skills")
    assert c.calls[0]["body"] == {"mem_cube_id": "shared:skills"}


# ─── Configuration ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("base", "key"),
    [("", KEY), ("http://x", ""), ("", "")],
)
def test_unconfigured_client_is_not_available(base, key):
    assert AgentApiClient(base, key).configured is False


def test_unconfigured_client_raises_before_opening_a_connection():
    opened = []
    c = AgentApiClient("", "", opener=lambda *a, **k: opened.append(1))
    with pytest.raises(MemosError, match="not configured"):
        c.whoami()
    assert opened == [], "must fail before any transport work"


# ─── Error translation ──────────────────────────────────────────────────────


def test_http_error_carries_the_status():
    err = urllib.error.HTTPError(
        "http://x", 403, "Forbidden", {}, io.BytesIO(b'{"detail":"no grant"}')
    )
    c = make_client(lambda _n: err)
    with pytest.raises(MemosError) as exc:
        c.search({})
    assert exc.value.status == 403
    assert "no grant" in str(exc.value), "the server's reason must reach the log"


def test_connection_failure_becomes_a_memos_error():
    c = make_client(lambda _n: urllib.error.URLError("connection refused"))
    with pytest.raises(MemosError, match="connection refused"):
        c.search({})


def test_timeout_becomes_a_memos_error():
    c = make_client(lambda _n: TimeoutError("timed out"))
    with pytest.raises(MemosError, match="timed out"):
        c.search({})


def test_malformed_json_becomes_a_memos_error():
    def opener(req, timeout=None):
        return FakeResponse(b"not json at all")

    with pytest.raises(MemosError, match="malformed JSON"):
        AgentApiClient("http://x", KEY, opener=opener).search({})


# ─── Response normalisation ─────────────────────────────────────────────────


def test_empty_body_is_an_empty_dict():
    def opener(req, timeout=None):
        return FakeResponse(b"")

    assert AgentApiClient("http://x", KEY, opener=opener).search({}) == {}


def test_non_object_body_is_wrapped_so_callers_can_use_get():
    def opener(req, timeout=None):
        return FakeResponse(b"[1, 2]")

    assert AgentApiClient("http://x", KEY, opener=opener).search({}) == {"data": [1, 2]}
