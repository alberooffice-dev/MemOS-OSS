"""Hermes ``MemoryProvider`` backed by a shared MemOS server.

Alternative to ``memos-local-plugin/adapters/hermes``, which reaches its memory
through a Node.js bridge subprocess over stdio into a local SQLite database.
That design is per-host by construction: three agents on three hosts get three
disjoint memories.

Only the transport differs. This implements the same
``agent.memory_provider.MemoryProvider`` contract and speaks HTTP to
``/agent/*``, so identity and cube access are decided server-side from the API
key rather than asserted by the client.

Three contract details worth stating, each of which was a real defect caught by
checking against the host's ABC:

1. **Tool schemas use ``parameters``, not ``input_schema``.** Hermes'
   ``normalize_tool_schema`` expects the OpenAI function form and wraps it as
   ``{"type": "function", "function": schema}``. An Anthropic-style
   ``input_schema`` still registers — the name resolves — but the model is told
   the tool takes no arguments. Silent and total.
2. **Buffering is deduplicated.** ``sync_turn`` receives one turn at a time
   while ``on_pre_compress`` and ``on_session_end`` hand over the *entire*
   history. Buffering from both without dedup re-extracts the whole
   conversation at every boundary.
3. **Session id is captured at flush time.** ``on_session_switch`` flushes
   before re-pointing, so buffered turns are attributed to the session they
   happened in rather than to whatever ``/resume`` switched to.

Configuration (environment):

    MEMOS_SERVER_URL              https://memos.internal
    MEMOS_API_KEY                 krlk_<64 hex>
    MEMOS_RECALL_TOP_K            8
    MEMOS_RECALL_MODE             fast | fine | mixture
    MEMOS_TIMEOUT_MS              1200
    MEMOS_FLUSH_EVERY_MESSAGES    12
"""

from __future__ import annotations

import logging
import os
import threading

from typing import Any

from .client import AgentApiClient, MemosError


try:  # pragma: no cover — provided by the host at runtime
    from agent.memory_provider import MemoryProvider  # type: ignore
except Exception:  # pragma: no cover  # noqa: BLE001

    class MemoryProvider:  # type: ignore[no-redef]
        """Stand-in so the module imports outside the Hermes host."""


logger = logging.getLogger(__name__)

PLUGIN_ID = "memos-server"
MEMORY_HEADER = "## Relevant memory"


class MemosServerProvider(MemoryProvider):
    """Hermes memory provider over the scoped MemOS agent API."""

    def __init__(self, client: AgentApiClient | None = None) -> None:
        self._top_k = int(os.environ.get("MEMOS_RECALL_TOP_K", "8"))
        self._mode = os.environ.get("MEMOS_RECALL_MODE", "fast")
        self._timeout = float(os.environ.get("MEMOS_TIMEOUT_MS", "8000")) / 1000.0
        self._flush_every = int(os.environ.get("MEMOS_FLUSH_EVERY_MESSAGES", "12"))

        self.client = client or AgentApiClient(
            os.environ.get("MEMOS_SERVER_URL", ""),
            os.environ.get("MEMOS_API_KEY", ""),
            timeout=self._timeout,
        )

        self._session_id = ""
        self._turn_number = 0
        self._scope: dict[str, Any] = {}

        # Prefetch runs on a worker so the recall round-trip overlaps the host's
        # own turn setup; `prefetch()` joins it.
        self._prefetch_lock = threading.Lock()
        self._prefetch_result = ""
        self._prefetch_thread: threading.Thread | None = None

        # Turn buffer, flushed in batches rather than per turn so the server's
        # mem_reader extracts across turns instead of memorising fragments.
        # Guarded: `sync_turn` (host thread) and `_flush` (worker) both touch it.
        self._pending_lock = threading.Lock()
        self._pending: list[dict[str, str]] = []
        self._seen: set[tuple[str, str]] = set()

    # ─── Identity / lifecycle ───────────────────────────────────────────────

    @property
    def name(self) -> str:
        return PLUGIN_ID

    def is_available(self) -> bool:
        # Config check only — the ABC forbids network calls here.
        return self.client.configured

    def initialize(self, session_id: str, **_kwargs: Any) -> None:
        self._session_id = session_id or ""
        self._turn_number = 0
        with self._pending_lock:
            self._pending.clear()
            self._seen.clear()
        try:
            self._scope = self.client.whoami()
            logger.info(
                "[memos] connected as %s -> read=%s write=%s",
                self._scope.get("principal"),
                self._scope.get("readable_cube_ids"),
                self._scope.get("writable_cube_ids"),
            )
        except MemosError as e:
            # Never block session start on the memory server. `is_available`
            # stays true so later turns retry; recall degrades to empty.
            logger.warning("[memos] whoami failed, continuing without scope: %s", e)
            self._scope = {}

    def shutdown(self) -> None:
        self._flush(block=True)

    # ─── Turn hooks ─────────────────────────────────────────────────────────

    def on_turn_start(self, turn_number: int, message: str, **_kwargs: Any) -> None:
        # Accounting only. Buffering the user message here *and* in `sync_turn`
        # would store every user line twice.
        self._turn_number = int(turn_number or 0)

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
        messages: list[dict[str, Any]] | None = None,
    ) -> None:
        """Buffer a completed turn; flush in batches. Must not block."""
        buffered = self._buffer(
            [
                {"role": role, "content": content}
                for role, content in (("user", user_content), ("assistant", assistant_content))
                if isinstance(content, str) and content.strip()
            ]
        )
        if buffered >= self._flush_every:
            self._flush(block=False)

    def on_session_switch(
        self,
        new_session_id: str,
        *,
        parent_session_id: str = "",
        reset: bool = False,
        rewound: bool = False,
        **_kwargs: Any,
    ) -> None:
        """Flush under the *old* session id, then re-point at the new one."""
        self._flush(block=True)
        self._session_id = new_session_id or ""
        self._turn_number = 0
        # Scoped per session: identical content in a new session is a genuinely
        # new memory, not a duplicate of the old one.
        with self._pending_lock:
            self._seen.clear()

    def on_pre_compress(self, messages: list[dict[str, Any]]) -> str:
        """Persist before the host discards context.

        Returns "" — recall is injected via `prefetch`, and returning text here
        would duplicate it inside the compressed context.
        """
        self._buffer(self._normalise(messages))
        self._flush(block=False)
        return ""

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        self._buffer(self._normalise(messages))
        self._flush(block=True)

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        """Start recall in the background; `prefetch` collects it."""
        if not self.is_available() or not (query or "").strip():
            return
        if self._prefetch_thread and self._prefetch_thread.is_alive():
            return

        def _run() -> None:
            text = self._recall(query, session_id or self._session_id)
            with self._prefetch_lock:
                self._prefetch_result = text

        self._prefetch_thread = threading.Thread(target=_run, daemon=True)
        self._prefetch_thread.start()

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Return the memory block to inject before the next model call."""
        if not self.is_available():
            return ""
        thread = self._prefetch_thread
        if thread and thread.is_alive():
            thread.join(timeout=self._timeout)
        with self._prefetch_lock:
            cached = self._prefetch_result
            self._prefetch_result = ""
        return cached or self._recall(query, session_id or self._session_id)

    def system_prompt_block(self) -> str:
        skills = self.skill_catalogue()
        if not skills:
            return ""
        lines = ["## Shared skills available", ""]
        lines += [f"- **{n}** — {d}" for n, d in skills]
        lines.append("")
        lines.append("Call `memos_skill_list` for the full catalogue before starting a task.")
        return "\n".join(lines)

    # ─── Agent-callable tools ───────────────────────────────────────────────

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """OpenAI function form — see module docstring, point 1."""
        return [
            {
                "name": "memos_search",
                "description": (
                    "Search long-term memory for past experience, decisions and shared "
                    "skills. Use when the task resembles something done before."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "What to look for"},
                        "top_k": {"type": "integer", "default": 8},
                        "cube_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Restrict to these cubes; omit to search every granted cube"
                            ),
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "memos_remember",
                "description": (
                    "Store a durable fact or lesson in this agent's own memory. Use for "
                    "things worth recalling in a future session, not transient task state."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"content": {"type": "string"}},
                    "required": ["content"],
                },
            },
            {
                "name": "memos_skill_list",
                "description": "List skills published to the shared skill cube.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "memos_publish_user_context",
                "description": (
                    "Publish a deliberate claim into the shared user-context cube. "
                    "Use for decisions, preferences, corrections, verified facts, or "
                    "handoffs that other agents should know. Never use for secrets, "
                    "balances, or volatile state."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "type": {
                            "type": "string",
                            "enum": ["decision", "preference", "correction", "verified-fact", "handoff"],
                        },
                        "content": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "1-3 short lines, ≤200 chars each.",
                        },
                        "source": {
                            "type": "string",
                            "enum": ["user-explicit", "live-check", "reviewed-doc"],
                        },
                        "confidence": {"type": "string", "enum": ["confirmed"]},
                        "validity": {
                            "type": "string",
                            "description": "'permanent' or ISO date YYYY-MM-DD for review.",
                        },
                    },
                    "required": ["type", "content", "source", "confidence", "validity"],
                },
            },
        ]

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **_kwargs: Any) -> str:
        try:
            if tool_name == "memos_search":
                res = self.client.search(
                    {
                        "query": args["query"],
                        "top_k": int(args.get("top_k", self._top_k)),
                        "mode": self._mode,
                        "readable_cube_ids": args.get("cube_ids"),
                        "include_skill_memory": True,
                    }
                )
                return self._format(res) or "No relevant memories found."

            if tool_name == "memos_remember":
                self.client.add(
                    {
                        "memory_content": args["content"],
                        "session_id": self._session_id,
                        "async_mode": "async",
                    }
                )
                return "Stored."

            if tool_name == "memos_skill_list":
                skills = self.skill_catalogue()
                if not skills:
                    return "No shared skills available."
                return "\n".join(f"- {n}: {d}" for n, d in skills)

            if tool_name == "memos_publish_user_context":
                res = self.client.publish_user_context(
                    {
                        "type": args["type"],
                        "content": args["content"],
                        "source": args["source"],
                        "confidence": args["confidence"],
                        "validity": args["validity"],
                        "session_id": self._session_id,
                    }
                )
                return "Published to shared context."

            return f"Unknown tool: {tool_name}"
        except (MemosError, KeyError, ValueError) as e:
            logger.warning("[memos] tool %s failed: %s", tool_name, e)
            return f"Memory unavailable: {e}"

    # ─── Internals ──────────────────────────────────────────────────────────

    def _recall(self, query: str, session_id: str) -> str:
        try:
            res = self.client.search(
                {
                    "query": query,
                    "top_k": self._top_k,
                    "mode": self._mode,
                    "session_id": session_id,
                    "include_skill_memory": True,
                }
            )
        except MemosError as e:
            # Recall sits on the turn's critical path. Degrade to no memory
            # rather than failing the turn.
            logger.warning("[memos] recall failed: %s", e)
            return ""
        body = self._format(res)
        return f"{MEMORY_HEADER}\n\n{body}\n" if body else ""

    def skill_catalogue(self) -> list[tuple[str, str]]:
        """(name, one-line description) for each skill in the shared cube."""
        shared = next(
            (c for c in self._scope.get("readable_cube_ids", []) if c.startswith("shared:")),
            "",
        )
        if not shared:
            return []
        try:
            res = self.client.skills(shared)
        except MemosError as e:
            logger.warning("[memos] skill catalogue failed: %s", e)
            return []

        out: list[tuple[str, str]] = []
        for bucket in (res.get("data") or {}).get("skill_mem", []):
            for item in bucket.get("memories", []):
                meta = item.get("metadata") or {}
                name = meta.get("key") or meta.get("name") or item.get("id", "")
                first_line = (item.get("memory") or "").strip().splitlines()
                if name:
                    out.append((name, first_line[0][:160] if first_line else ""))
        return out

    def _buffer(self, messages: list[dict[str, str]]) -> int:
        """Append messages not already buffered. Returns the buffer length.

        See module docstring, point 2 — the three entry points overlap.
        """
        with self._pending_lock:
            for m in messages:
                key = (m["role"], m["content"])
                if key in self._seen:
                    continue
                self._seen.add(key)
                self._pending.append(m)
            return len(self._pending)

    def _flush(self, *, block: bool) -> None:
        if not self.is_available():
            return
        with self._pending_lock:
            if not self._pending:
                return
            batch = self._pending[:]
            self._pending.clear()

        payload = {
            "messages": batch,
            "session_id": self._session_id,
            "async_mode": "async",
        }

        def _run() -> None:
            try:
                self.client.add(payload)
            except MemosError as e:
                # Re-buffer so the next boundary retries. `_seen` already holds
                # these, so no duplicate is created.
                with self._pending_lock:
                    self._pending[:0] = batch
                logger.warning("[memos] add failed, %d messages requeued: %s", len(batch), e)

        if block:
            _run()
        else:
            threading.Thread(target=_run, daemon=True).start()

    @staticmethod
    def _normalise(messages: list[dict[str, Any]] | None) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for m in messages or []:
            role, content = m.get("role"), m.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                out.append({"role": role, "content": content})
        return out

    @staticmethod
    def _format(res: dict[str, Any]) -> str:
        data = res.get("data") or {}
        lines: list[str] = []
        for entry in data.get("text_mem", [])[:20]:
            items = entry.get("memories", []) if "memories" in entry else [entry]
            for mem in items:
                text = (mem.get("memory") or "").strip()
                if text:
                    lines.append(f"- {text}")
        for entry in data.get("skill_mem", []):
            for mem in entry.get("memories", []):
                name = (mem.get("metadata") or {}).get("key", "skill")
                text = (mem.get("memory") or "").strip()[:400]
                if text:
                    lines.append(f"- [skill:{name}] {text}")
        return "\n".join(lines)
