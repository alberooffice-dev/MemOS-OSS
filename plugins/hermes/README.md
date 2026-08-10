# memos-server — Hermes plugin for shared MemOS memory

A `hermes-agent` memory provider that keeps its memory on a **shared MemOS
server** instead of on the local host, so several agents on several hosts see
one memory with per-agent isolation and a shared skill library.

## How this differs from `memos-local-plugin`

`apps/memos-local-plugin/adapters/hermes` reaches its memory through a Node.js
bridge subprocess over stdio into a local SQLite database. That is per-host by
construction: three agents on three hosts get three disjoint memories.

This plugin changes only the transport. Same `MemoryProvider` contract, but it
speaks HTTP to `/agent/*` on a MemOS server:

```
  Hermes host
      │  agent.memory_provider.MemoryProvider   (unchanged contract)
      ▼
  MemosServerProvider ──▶ AgentApiClient
      │  HTTPS + Bearer krlk_…    ← replaces bridge.cjs / JSON-RPC / SQLite
      ▼
  MemOS  /agent/{whoami,search,add,skills}
      │  Depends(get_agent_scope)
      ▼
  SearchHandler / AddHandler → Single/CompositeCubeView → graph DB
```

**Identity is server-side.** The client never sends `user_id` or
`writable_cube_ids`; the server derives both from the API key. An agent cannot
address a cube it was not granted, whatever it puts in the request body.

Standard library only — no pip step, matching `pip_dependencies: []`.

## Install

```bash
HERMES_HOME=~/.hermes ./install.sh

export MEMOS_SERVER_URL=https://memos.internal
export MEMOS_API_KEY=krlk_…        # this agent's own key, never a shared one
```

Restart Hermes. The provider stays inactive until both variables are set
(`is_available()` returns `False`), so a half-configured host degrades to no
memory rather than erroring.

Confirm the grant resolved before debugging retrieval:

```bash
curl -sH "Authorization: Bearer $MEMOS_API_KEY" "$MEMOS_SERVER_URL/agent/whoami"
# {"principal":"hermes-main","user_id":"alice",
#  "readable_cube_ids":["agent:hermes","user:alice","shared:skills"],
#  "writable_cube_ids":["agent:hermes"],"grant_source":"env"}
```

`/agent/whoami` exists to separate "bad grant" from "empty cube" without a
search round-trip.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `MEMOS_SERVER_URL` | — | Server root. Required. |
| `MEMOS_API_KEY` | — | This agent's key. Required. |
| `MEMOS_RECALL_TOP_K` | `8` | Textual memories per recall |
| `MEMOS_RECALL_MODE` | `fast` | `fast` \| `fine` \| `mixture`; `fine` is slower |
| `MEMOS_TIMEOUT_MS` | `1200` | Per-request timeout — recall is on the turn's critical path |
| `MEMOS_FLUSH_EVERY_MESSAGES` | `12` | Buffered messages before a background flush |

## Layout

| File | Responsibility |
|---|---|
| `memos_server_provider/client.py` | `AgentApiClient` — URLs, auth header, timeouts, error translation |
| `memos_server_provider/provider.py` | Hook semantics — buffering, dedup, prefetch threading, failure posture |
| `memos_server_provider/__init__.py` | Exports the class and a ready `provider` instance |

The provider takes a client instance, so tests inject a fake and never touch
`urllib`.

## Behaviour worth knowing

**Recall never fails a turn.** Every failure path degrades to "no memory": a
failed `whoami` leaves the scope empty and the provider available so later turns
retry, `_recall` returns `""`, and tool calls return `"Memory unavailable: …"`.

**Writes are batched, not per turn.** `sync_turn` buffers; a flush happens every
`MEMOS_FLUSH_EVERY_MESSAGES` messages and at session boundaries. One add call
covering several turns lets the server's `mem_reader` extract across them
instead of memorising isolated fragments. A failed flush **re-buffers** rather
than dropping.

**Buffering is deduplicated.** `sync_turn` sees one turn; `on_pre_compress` and
`on_session_end` see the *entire* history. Without dedup the conversation would
be re-extracted at every boundary.

**Session id is captured at flush time.** `on_session_switch` flushes before
re-pointing, so turns are attributed to the session they happened in rather
than to whatever `/resume` switched to.

**Tool schemas use `parameters`.** Hermes' `normalize_tool_schema` expects the
OpenAI function form. An Anthropic-style `input_schema` still registers — the
name resolves — but the model is told the tool takes no arguments.

## Tests

```bash
python -m pytest tests/ -q      # 43 cases
```

Fully mocked: no network, and the suite imports only this package plus the
standard library — not `memos` — so it is independent of the server's import
chain.

What the tests cannot cover: they mock the transport, so they prove the
client's *intent*, not that the server accepts it. Contract drift between these
payloads and `APISearchRequest` / `APIADDRequest` would pass here and fail
against a real deployment.

## Server side

This plugin needs the scoped agent API — `src/memos/api/routers/agent_router.py`
mounted, `AUTH_ENABLED=true`, and a cube grant for this agent's key. Topology,
grant configuration and the rollout order are in
[`docs/research/hermes-integration/ARCHITECTURE.md`](../../docs/research/hermes-integration/ARCHITECTURE.md).
