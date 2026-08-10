"""
Per-agent cube scoping for the MemOS server API.

The stock data path (`/product/*`) lets the caller assert both its identity
(`user_id`) and the cubes it wants to touch (`readable_cube_ids` /
`writable_cube_ids`). See `memos.api.routers.server_router` — no endpoint there
declares an auth dependency. That is workable for a single-tenant deployment
and unusable when several agents on several hosts share one server.

This module supplies half of the missing binding: **authenticated principal →
the set of cubes it may read and write**. It answers "*which* cube?" and
nothing else — it takes the principal as already proven.

Proving it is `memos.api.middleware.agent_token`'s job. That split matters:
`auth.py` cannot be used for the `/agent/*` surface, because with
``AUTH_ENABLED=false`` (the assistai deployment) `verify_api_key` reads the
principal out of the caller's own ``X-User-Name`` header. Feeding that into the
grant lookup would let any client select its own scope. `get_agent_scope`
therefore authenticates via `agent_token.authenticate_agent`, never
`verify_api_key`. `/product/*` keeps using `auth.py` exactly as before.

Grant sources, in priority order:

1. ``MEMOS_AGENT_SCOPES`` — a JSON object, principal → grant. No database
   required; suitable for a fixed, small fleet of agents.
2. PostgreSQL table ``agent_cube_grants`` (see ``AGENT_CUBE_GRANTS_DDL``), used
   when ``MEMOS_AGENT_SCOPES`` does not cover the principal and
   ``psycopg2`` is importable.

Example ``MEMOS_AGENT_SCOPES`` — the assistai test placement, whose only agent
is Dedus (an OpenClaw instance) plus a curator principal for ops::

    {
      "dedus":   {"user_id": "dedus", "read": ["agent:dedus", "user:dedus", "shared:skills"],
                                      "write": ["agent:dedus"]},
      "curator": {"user_id": "admin", "read": ["*"], "write": ["shared:skills"], "admin": true}
    }

Each principal here must also appear in ``MEMOS_AGENT_TOKENS``; a grant without
a token is unreachable, and a token without a grant gets a 403.

Additional agents are added the same way. They are deliberately *not*
pre-listed: a grant for an agent that is not deployed is a live credential for
a cube nobody is watching.

Enforcement is **fail-closed**: a request naming a cube outside its grant is
rejected with 403 rather than silently narrowed, so misconfiguration surfaces
at the client instead of turning into confusing empty results.
"""

from __future__ import annotations

import json
import os

from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, Request

import memos.log

from memos.api.middleware.agent_token import AgentIdentity, authenticate_agent


logger = memos.log.get_logger(__name__)

# Environment configuration
SCOPE_ENFORCED = os.getenv("AGENT_SCOPE_ENFORCED", "true").lower() == "true"
SCOPE_ENV_VAR = "MEMOS_AGENT_SCOPES"

# Wildcard grant. Only honoured for read; a write wildcard is rejected at load
# time because "this principal may write every cube" is never what you want for
# an agent and is almost always a config typo.
WILDCARD = "*"

AGENT_CUBE_GRANTS_DDL = """
CREATE TABLE IF NOT EXISTS agent_cube_grants (
    principal   TEXT    NOT NULL,
    cube_id     TEXT    NOT NULL,
    can_read    BOOLEAN NOT NULL DEFAULT TRUE,
    can_write   BOOLEAN NOT NULL DEFAULT FALSE,
    user_id     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (principal, cube_id)
);
CREATE INDEX IF NOT EXISTS idx_agent_cube_grants_principal
    ON agent_cube_grants(principal);
"""


class ScopeConfigError(RuntimeError):
    """Raised when the grant configuration itself is malformed."""


@dataclass(frozen=True)
class AgentScope:
    """What one authenticated principal is allowed to do.

    Attributes:
        principal: Stable id of the caller — the ``user_name`` on the API key.
        user_id: The MemOS ``user_id`` this principal acts as. Requests may not
            override it; whatever the body says is replaced by this value.
        readable: Cube ids this principal may search. ``("*",)`` means any.
        writable: Cube ids this principal may add to. Never wildcard.
        is_admin: Bypasses cube checks entirely (curator / ops tooling).
    """

    principal: str
    user_id: str
    readable: tuple[str, ...] = ()
    writable: tuple[str, ...] = ()
    is_admin: bool = False
    source: str = "unknown"
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def reads_any(self) -> bool:
        return self.is_admin or WILDCARD in self.readable

    def may_read(self, cube_id: str) -> bool:
        return self.reads_any or cube_id in self.readable

    def may_write(self, cube_id: str) -> bool:
        return self.is_admin or cube_id in self.writable

    @property
    def user_context_cube_id(self) -> str | None:
        return self.meta.get("user_context")

    def user_context_cube(self) -> str | None:
        return self.meta.get("user_context")

    def may_publish_user_context(self, cube_id: str) -> bool:
        return cube_id is not None and cube_id == self.meta.get("user_context")

    def default_read_cubes(self) -> list[str]:
        """Cubes to search when the request names none.

        A wildcard principal has no meaningful default — searching "every cube
        on the server" is not a sensible implicit behaviour — so it falls back
        to the principal's own user cube.
        """
        concrete = [c for c in self.readable if c != WILDCARD]
        return concrete or [self.user_id]

    def default_write_cube(self) -> str:
        """The single cube to write when the request names none.

        Deliberately singular. `CompositeCubeView.add_memories` fans a write out
        to *every* cube it is given (see `multi_mem_cube/composite_cube.py`),
        so an implicit multi-cube write would silently duplicate every memory.
        """
        if self.writable:
            return self.writable[0]
        return self.user_id


def _as_tuple(value: Any, field_name: str, principal: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ScopeConfigError(
            f"{SCOPE_ENV_VAR}[{principal!r}].{field_name} must be a list of non-empty strings"
        )
    # dict.fromkeys preserves order while de-duplicating, matching the
    # normalisation the handlers already apply in _resolve_cube_ids().
    return tuple(dict.fromkeys(value))


def _scope_from_mapping(principal: str, raw: Any, source: str) -> AgentScope:
    if not isinstance(raw, dict):
        raise ScopeConfigError(f"{SCOPE_ENV_VAR}[{principal!r}] must be an object")

    readable = _as_tuple(raw.get("read"), "read", principal)
    writable = _as_tuple(raw.get("write"), "write", principal)

    if WILDCARD in writable:
        raise ScopeConfigError(
            f"{SCOPE_ENV_VAR}[{principal!r}].write may not contain {WILDCARD!r}; "
            "list the writable cubes explicitly"
        )

    user_id = raw.get("user_id") or principal
    if not isinstance(user_id, str) or not user_id:
        raise ScopeConfigError(f"{SCOPE_ENV_VAR}[{principal!r}].user_id must be a non-empty string")

    # A principal can always read what it can write; encoding that here keeps
    # the config short and removes a whole class of "why is my own memory
    # invisible" support questions.
    merged_read = tuple(dict.fromkeys((*readable, *writable)))

    return AgentScope(
        principal=principal,
        user_id=user_id,
        readable=merged_read,
        writable=writable,
        is_admin=bool(raw.get("admin", False)),
        source=source,
        meta={k: v for k, v in raw.items() if k not in {"read", "write", "user_id", "admin"}},
    )


def load_env_scopes() -> dict[str, AgentScope]:
    """Parse ``MEMOS_AGENT_SCOPES``. Returns {} when unset."""
    raw = os.getenv(SCOPE_ENV_VAR, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ScopeConfigError(f"{SCOPE_ENV_VAR} is not valid JSON: {e}") from e
    if not isinstance(parsed, dict):
        raise ScopeConfigError(f"{SCOPE_ENV_VAR} must be a JSON object of principal -> grant")
    return {p: _scope_from_mapping(p, g, source="env") for p, g in parsed.items()}


def load_db_scope(principal: str) -> AgentScope | None:
    """Look the principal up in ``agent_cube_grants``. None when unavailable."""
    try:
        import psycopg2
    except ImportError:
        return None

    try:
        conn = psycopg2.connect(
            host=os.getenv("POSTGRES_HOST", "postgres"),
            port=int(os.getenv("POSTGRES_PORT", "5432")),
            user=os.getenv("POSTGRES_USER", "memos"),
            password=os.getenv("POSTGRES_PASSWORD", ""),
            dbname=os.getenv("POSTGRES_DB", "memos"),
            connect_timeout=10,
        )
    except Exception as e:
        logger.error(f"[agent_scope] cannot reach grant database: {e}")
        return None

    try:
        with conn, conn.cursor() as cur:
            cur.execute(
                "SELECT cube_id, can_read, can_write, user_id "
                "FROM agent_cube_grants WHERE principal = %s",
                (principal,),
            )
            rows = cur.fetchall()
    except Exception as e:
        logger.error(f"[agent_scope] grant lookup failed for {principal!r}: {e}")
        return None
    finally:
        conn.close()

    if not rows:
        return None

    readable = [r[0] for r in rows if r[1]]
    writable = [r[0] for r in rows if r[2]]
    user_id = next((r[3] for r in rows if r[3]), principal)
    return _scope_from_mapping(
        principal,
        {"read": readable, "write": writable, "user_id": user_id},
        source="db",
    )


def resolve_scope_for_principal(principal: str, *, is_master_key: bool = False) -> AgentScope:
    """Map an **already authenticated** principal to its cube grant.

    The caller is responsible for having proved the principal. Nothing in here
    authenticates; passing an unverified, client-supplied name defeats the
    whole module. `get_agent_scope` obtains one from
    `agent_token.authenticate_agent`.

    Raises:
        HTTPException 403: the principal has no grant and enforcement is on.
    """
    principal = principal or "unknown"

    # A master key is the ops escape hatch; it keeps working when the grant
    # table is empty, which is what you need to bootstrap the deployment.
    if is_master_key:
        return AgentScope(
            principal=principal,
            user_id=principal,
            readable=(WILDCARD,),
            writable=(),
            is_admin=True,
            source="master_key",
        )

    scope = load_env_scopes().get(principal) or load_db_scope(principal)
    if scope is not None:
        return scope

    if not SCOPE_ENFORCED:
        # Reproduces the legacy open behaviour so an existing deployment can
        # roll this out without a flag day. Loud on purpose.
        logger.warning(
            "[agent_scope] no grant for principal %r and AGENT_SCOPE_ENFORCED=false; "
            "falling back to unrestricted access",
            principal,
        )
        return AgentScope(
            principal=principal,
            user_id=principal,
            readable=(WILDCARD,),
            writable=(),
            is_admin=True,
            source="unenforced_fallback",
        )

    raise HTTPException(
        status_code=403,
        detail=f"No cube grant configured for principal '{principal}'",
    )


def resolve_scope(auth: dict[str, Any]) -> AgentScope:
    """Adapter for callers holding a `verify_api_key`-shaped auth dict.

    Only safe when that dict came from a path that actually authenticated.
    `verify_api_key` does not always do so — with ``AUTH_ENABLED=false`` it
    fills ``user_name`` from the client's ``X-User-Name`` header — which is why
    the HTTP dependency below no longer routes through it.
    """
    return resolve_scope_for_principal(
        auth.get("user_name") or "unknown",
        is_master_key=bool(auth.get("is_master_key")),
    )


async def get_agent_scope(request: Request) -> AgentScope:
    """FastAPI dependency: authenticated principal → `AgentScope`.

    Deliberately does **not** depend on `verify_api_key`. That function's
    ``AUTH_ENABLED=false`` branch derives the principal from the caller's own
    ``X-User-Name`` header, and its ``is_internal_request`` branch grants
    ``user_name="internal"`` with every scope to anything connecting from
    ``127.0.0.1`` — where the agent on assistai happens to sit. Either one
    would let a caller pick its own cube grant.

    `agent_token.authenticate_agent` proves the principal from a token digest
    instead, and fails closed when unconfigured.
    """
    identity: AgentIdentity = authenticate_agent(request)
    scope = resolve_scope_for_principal(
        identity.principal, is_master_key=identity.is_master_key
    )
    # Stash it so logging/tracing middleware can attribute the request without
    # re-resolving grants.
    request.state.agent_scope = scope
    request.state.agent_identity = identity
    return scope


# ─── Request narrowing ──────────────────────────────────────────────────────
#
# These operate structurally (getattr / pydantic `model_copy`) rather than
# importing the request models, so they stay usable from the MCP path and from
# tests that do not want the whole `product_models` import graph.


def _requested(req: Any, attr: str) -> list[str] | None:
    value = getattr(req, attr, None)
    if not value:
        return None
    return list(dict.fromkeys(value))


def _reject(kind: str, cubes: list[str], scope: AgentScope) -> None:
    raise HTTPException(
        status_code=403,
        detail=(
            f"Principal '{scope.principal}' has no {kind} grant for cube(s): "
            f"{', '.join(sorted(cubes))}"
        ),
    )


def scope_search_request(search_req: Any, scope: AgentScope) -> Any:
    """Return a copy of `search_req` restricted to the principal's read grant.

    - ``user_id`` is overwritten with the scope's — a client cannot act as
      another user.
    - ``readable_cube_ids`` unset → the principal's default read set. Without
      this the handler would fall back to ``[user_id]``
      (`search_handler.py::_resolve_cube_ids`), which is not the topology we
      want for shared skills.
    - Any requested cube outside the grant → 403.
    """
    requested = _requested(search_req, "readable_cube_ids")
    if requested is None:
        cubes = scope.default_read_cubes()
    else:
        denied = [c for c in requested if not scope.may_read(c)]
        if denied:
            _reject("read", denied, scope)
        cubes = requested

    return search_req.model_copy(update={"user_id": scope.user_id, "readable_cube_ids": cubes})


def scope_add_request(add_req: Any, scope: AgentScope) -> Any:
    """Return a copy of `add_req` restricted to the principal's write grant.

    Unset ``writable_cube_ids`` resolves to exactly one cube — see
    `AgentScope.default_write_cube` for why a multi-cube default would be
    actively harmful.
    """
    requested = _requested(add_req, "writable_cube_ids")
    if requested is None:
        cubes = [scope.default_write_cube()]
    else:
        denied = [c for c in requested if not scope.may_write(c)]
        if denied:
            _reject("write", denied, scope)
        cubes = requested

    return add_req.model_copy(update={"user_id": scope.user_id, "writable_cube_ids": cubes})
