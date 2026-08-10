"""Stdlib HTTP client for the MemOS scoped agent API (``/agent/*``).

Split out from ``provider.py`` so the two concerns can be tested apart: this
module owns URL building, the auth header, timeouts and error translation;
the provider owns hook semantics. The provider takes a client instance, so
provider tests inject a fake and never touch ``urllib``.

Standard library only — ``plugin.yaml`` declares ``pip_dependencies: []``
because the Hermes host has no pip-install step.
"""

from __future__ import annotations

import contextlib
import json
import logging
import urllib.error
import urllib.request

from typing import Any


logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 5.0


class MemosError(RuntimeError):
    """Any failed call to the agent API.

    Carries ``status`` when the server answered, so callers can distinguish a
    scope problem (403) from an outage (None).
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class AgentApiClient:
    """Minimal client for ``/agent/{whoami,search,add,skills}``.

    Args:
        base_url: Server root, e.g. ``https://memos.internal``. Trailing
            slashes are stripped so path joining cannot produce ``//``.
        api_key: The agent's key. Sent as ``Authorization: Bearer <key>``;
            the server strips a ``bearer ``/``token `` prefix case-insensitively.
        timeout: Per-request timeout in seconds. Recall runs on the turn's
            critical path, so this is deliberately short.
        opener: Injection seam for tests — a callable with
            ``urllib.request.urlopen``'s signature.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_S,
        opener: Any = None,
        user_agent: str = "memos-server-hermes",
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._user_agent = user_agent

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    # ─── Endpoints ──────────────────────────────────────────────────────────

    def whoami(self) -> dict[str, Any]:
        """Resolved cube scope for this key.

        Worth calling at startup: it separates "bad grant" from "empty cube"
        without a search round-trip.
        """
        return self.request("GET", "/agent/whoami")

    def search(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/agent/search", payload)

    def add(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.request("POST", "/agent/add", payload)

    def skills(self, cube_id: str) -> dict[str, Any]:
        return self.request("POST", "/agent/skills", {"mem_cube_id": cube_id})

    def publish_user_context(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Publish a deliberate claim into the shared user-context cube.

        Schema (``UserContextPublishRequest``):

            type        — "decision" | "preference" | "correction" | "verified-fact" | "handoff"
            content     — list[str], 1-3 lines, ≤200 chars each, ≤500 total
            source      — "user-explicit" | "live-check" | "reviewed-doc"
            confidence  — "confirmed"
            validity    — "permanent" | ISO date (YYYY-MM-DD)
            session_id  — optional
        """
        return self.request("POST", "/agent/publish_user_context", payload)

    # ─── Transport ──────────────────────────────────────────────────────────

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.configured:
            raise MemosError("MemOS client is not configured (missing server URL or API key)")

        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "X-Memos-Client": self._user_agent,
            },
        )

        try:
            with self._opener(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            detail = ""
            # Body is diagnostics only — a failure reading it must never mask
            # the HTTPError we actually want to report.
            with contextlib.suppress(Exception):
                detail = e.read().decode("utf-8", errors="replace")[:300]
            raise MemosError(f"{method} {path} -> HTTP {e.code}: {detail}", status=e.code) from e
        except urllib.error.URLError as e:
            raise MemosError(f"{method} {path} -> {e.reason}") from e
        except OSError as e:  # socket.timeout is an OSError subclass
            raise MemosError(f"{method} {path} -> {e}") from e

        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as e:
            raise MemosError(f"{method} {path} -> malformed JSON: {e}") from e
        # A non-object body (list, bare string) would break every `.get` below.
        return parsed if isinstance(parsed, dict) else {"data": parsed}
