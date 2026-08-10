"""Isolated tests for `MemosServerProvider`. The client is a fake — no network.

Imports only the plugin package and the standard library; deliberately does not
import `memos`. Covers the parts that are easy to get wrong and expensive to
debug on a live host: tool-schema shape, buffer dedup across the three entry
points that all see the conversation, and session-switch attribution.
"""

from __future__ import annotations

import sys

from pathlib import Path

import pytest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memos_server_provider.client import MemosError
from memos_server_provider.provider import MemosServerProvider


SCOPE = {
    "principal": "hermes-main",
    "user_id": "alice",
    "readable_cube_ids": ["agent:hermes", "user:alice", "shared:skills"],
    "writable_cube_ids": ["agent:hermes"],
}


class FakeClient:
    """Records calls; each endpoint's reply is swappable per test."""

    def __init__(self, **replies):
        self.configured = True
        self.calls: list[tuple[str, dict]] = []
        self.replies = {"whoami": SCOPE, "search": {"data": {}}, "add": {}, "skills": {"data": {}}}
        self.replies.update(replies)

    def _reply(self, name, payload=None):
        self.calls.append((name, payload or {}))
        value = self.replies[name]
        if isinstance(value, Exception):
            raise value
        return value

    def whoami(self):
        return self._reply("whoami")

    def search(self, payload):
        return self._reply("search", payload)

    def add(self, payload):
        return self._reply("add", payload)

    def skills(self, cube_id):
        return self._reply("skills", {"mem_cube_id": cube_id})

    def of(self, name):
        return [p for n, p in self.calls if n == name]


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def provider(client):
    p = MemosServerProvider(client=client)
    p.initialize("sess-1")
    return p


# ─── Tool schemas ───────────────────────────────────────────────────────────


def test_tool_schemas_use_the_openai_parameters_key(provider):
    """Hermes wraps these as {"type":"function","function":<schema>}.

    An `input_schema` key registers a tool with no arguments at all.
    """
    for schema in provider.get_tool_schemas():
        assert "parameters" in schema, f"{schema['name']} must declare `parameters`"
        assert "input_schema" not in schema
        assert schema["parameters"]["type"] == "object"


def test_search_tool_declares_a_required_query(provider):
    search = next(s for s in provider.get_tool_schemas() if s["name"] == "memos_search")
    assert search["parameters"]["required"] == ["query"]
    assert "query" in search["parameters"]["properties"]


def test_tool_names_are_namespaced(provider):
    """Unprefixed names collide with Hermes core tools and are dropped."""
    assert all(s["name"].startswith("memos_") for s in provider.get_tool_schemas())


# ─── Availability and identity ──────────────────────────────────────────────


def test_provider_is_unavailable_without_config(client):
    client.configured = False
    assert MemosServerProvider(client=client).is_available() is False


def test_is_available_makes_no_network_call(client):
    """The ABC forbids network calls in is_available()."""
    MemosServerProvider(client=client).is_available()
    assert client.calls == []


def test_initialize_records_the_server_side_scope(provider, client):
    assert provider._scope["user_id"] == "alice"
    assert client.of("whoami") == [{}]


def test_initialize_survives_an_unreachable_server(client):
    client.replies["whoami"] = MemosError("connection refused")
    p = MemosServerProvider(client=client)
    p.initialize("sess-1")
    assert p._scope == {}
    assert p.is_available() is True, "must stay available so later turns retry"


# ─── Turn buffering ─────────────────────────────────────────────────────────


def test_sync_turn_buffers_both_sides(provider):
    provider.sync_turn("hello", "hi there")
    assert provider._pending == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi there"},
    ]


def test_on_turn_start_does_not_double_buffer(provider):
    """on_turn_start is accounting only; sync_turn owns the buffer."""
    provider.on_turn_start(1, "hello")
    provider.sync_turn("hello", "hi")
    assert [m["content"] for m in provider._pending] == ["hello", "hi"]


def test_session_end_does_not_resend_already_buffered_turns(provider, client):
    """The host hands the *full* history to on_session_end."""
    provider.sync_turn("hello", "hi")
    provider.on_session_end(
        [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
    )
    adds = client.of("add")
    assert len(adds) == 1
    assert [m["content"] for m in adds[0]["messages"]] == ["hello", "hi"]


def test_pre_compress_does_not_resend_buffered_turns(provider, client):
    provider.sync_turn("hello", "hi")
    assert (
        provider.on_pre_compress(
            [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
        )
        == ""
    ), "returning text here would duplicate the prefetch block"
    assert [m["content"] for m in client.of("add")[0]["messages"]] == ["hello", "hi"]


def test_flush_batches_at_the_threshold(provider, client):
    provider._flush_every = 4
    provider.sync_turn("q1", "a1")
    assert client.of("add") == []
    provider.sync_turn("q2", "a2")
    assert len(client.of("add")) == 1
    assert provider._pending == []


def test_failed_flush_requeues_instead_of_dropping(provider, client):
    provider.sync_turn("hello", "hi")
    client.replies["add"] = MemosError("HTTP 503")
    provider._flush(block=True)
    assert [m["content"] for m in provider._pending] == ["hello", "hi"]


def test_non_string_content_is_skipped(provider):
    """Tool-call turns can carry structured content."""
    provider.sync_turn("hello", None)
    assert [m["content"] for m in provider._pending] == ["hello"]


def test_add_payload_omits_cube_and_user(provider, client):
    """Identity and the single write target are the server's decision."""
    provider.sync_turn("hello", "hi")
    provider.on_session_end([])
    payload = client.of("add")[0]
    assert "writable_cube_ids" not in payload
    assert "user_id" not in payload
    assert payload["async_mode"] == "async"


# ─── Session switching ──────────────────────────────────────────────────────


def test_session_switch_flushes_under_the_old_session_id(provider, client):
    provider.sync_turn("hello", "hi")
    provider.on_session_switch("sess-2")
    assert client.of("add")[0]["session_id"] == "sess-1"
    assert provider._session_id == "sess-2"


def test_repeat_content_in_a_new_session_is_kept(provider):
    provider.sync_turn("status?", "all good")
    provider.on_session_switch("sess-2")
    provider.sync_turn("status?", "all good")
    assert [m["content"] for m in provider._pending] == ["status?", "all good"]


# ─── Recall ─────────────────────────────────────────────────────────────────


def test_recall_degrades_to_empty_on_error(provider, client):
    """Recall is on the turn critical path; it must never raise."""
    client.replies["search"] = MemosError("timeout")
    assert provider.prefetch("anything") == ""


def test_recall_formats_text_and_skill_buckets(provider, client):
    client.replies["search"] = {
        "data": {
            "text_mem": [{"memories": [{"memory": "alice prefers ruff"}]}],
            "skill_mem": [
                {"memories": [{"memory": "run make openapi", "metadata": {"key": "openapi"}}]}
            ],
        }
    }
    out = provider.prefetch("lint")
    assert "alice prefers ruff" in out
    assert "[skill:openapi]" in out
    assert out.startswith("## Relevant memory")


def test_empty_recall_produces_no_header(provider):
    assert provider.prefetch("anything") == ""


def test_search_tool_reports_empty_rather_than_failing(provider):
    assert (
        provider.handle_tool_call("memos_search", {"query": "x"}) == "No relevant memories found."
    )


def test_tool_failure_is_reported_not_raised(provider, client):
    client.replies["search"] = MemosError("HTTP 403: no grant")
    assert "Memory unavailable" in provider.handle_tool_call("memos_search", {"query": "x"})


def test_unknown_tool_is_reported_not_raised(provider):
    assert "Unknown tool" in provider.handle_tool_call("memos_nope", {})


# ─── Skills ─────────────────────────────────────────────────────────────────


def test_skill_catalogue_reads_the_shared_cube(provider, client):
    client.replies["skills"] = {
        "data": {
            "skill_mem": [
                {
                    "memories": [
                        {"memory": "Run make openapi\nthen commit", "metadata": {"key": "openapi"}}
                    ]
                }
            ]
        }
    }
    assert provider.skill_catalogue() == [("openapi", "Run make openapi")]
    assert client.of("skills")[0]["mem_cube_id"] == "shared:skills"


def test_no_shared_cube_in_scope_means_no_catalogue_call(client):
    client.replies["whoami"] = {**SCOPE, "readable_cube_ids": ["agent:hermes"]}
    p = MemosServerProvider(client=client)
    p.initialize("s")
    assert p.skill_catalogue() == []
    assert client.of("skills") == [], "must not guess a cube name"


def test_system_prompt_block_lists_skills(provider, client):
    client.replies["skills"] = {
        "data": {
            "skill_mem": [
                {
                    "memories": [
                        {"memory": "Regenerate the contract", "metadata": {"key": "openapi"}}
                    ]
                }
            ]
        }
    }
    block = provider.system_prompt_block()
    assert "openapi" in block
    assert "Regenerate the contract" in block


def test_system_prompt_block_is_empty_without_skills(provider):
    assert provider.system_prompt_block() == ""
