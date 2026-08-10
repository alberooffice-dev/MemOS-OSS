"""
Agent-facing router: the `/product/*` capabilities, but cube-scoped.

`server_router` is deliberately left untouched — it is the algorithm-facing
contract and other components depend on its shape. This router mounts the same
handler instances behind a `Depends(get_agent_scope)` gate, so a request can
only reach the cubes its API key was granted.

It also reuses `server_router`'s module-level singletons rather than calling
`handlers.init_server()` again: that function builds the graph DB, vector DB,
embedder, reranker and scheduler, and running two sets of them against one
backing store is how you get duplicate scheduler consumers.

Mount alongside the existing router::

    from memos.api.routers.agent_router import router as agent_router
    app.include_router(server_router_module.router)
    app.include_router(agent_router)
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from memos.api import handlers
from memos.api.middleware.agent_scope import (
    AgentScope,
    get_agent_scope,
    scope_add_request,
    scope_search_request,
)
from memos.api.product_models import (
    APIADDRequest,
    APISearchRequest,
    GetMemoryRequest,
    GetMemoryResponse,
    MemoryResponse,
    SearchResponse,
)
from memos.api.routers import server_router as server_router_module
from memos.log import get_logger


logger = get_logger(__name__)

router = APIRouter(prefix="/agent", tags=["Agent API"])

# Reuse the already-constructed handlers. Importing the module is enough; its
# top-level `handlers.init_server()` has run exactly once per process.
_search_handler = server_router_module.search_handler
_add_handler = server_router_module.add_handler
_naive_mem_cube = server_router_module.naive_mem_cube


@router.get("/whoami", summary="Report the calling agent's resolved cube scope")
def whoami(scope: AgentScope = Depends(get_agent_scope)) -> dict[str, Any]:  # noqa: B008
    """Cheap self-check. Run this first when an agent's recall looks wrong —
    it distinguishes "bad grant" from "empty cube" without a search round-trip.
    """
    return {
        "principal": scope.principal,
        "user_id": scope.user_id,
        "readable_cube_ids": list(scope.readable),
        "writable_cube_ids": list(scope.writable),
        "is_admin": scope.is_admin,
        "grant_source": scope.source,
    }


@router.post(
    "/search", summary="Search memories within granted cubes", response_model=SearchResponse
)
def search_memories(
    search_req: APISearchRequest,
    scope: AgentScope = Depends(get_agent_scope),  # noqa: B008
):
    """Scoped `/product/search`.

    Omitting `readable_cube_ids` searches the principal's full read grant —
    typically `[agent:<self>, user:<owner>, shared:skills]` — which is the
    behaviour an agent wants on every turn.
    """
    scoped = scope_search_request(search_req, scope)
    logger.info(
        "[AgentAPI] search principal=%s cubes=%s mode=%s",
        scope.principal,
        scoped.readable_cube_ids,
        scoped.mode,
    )
    return _search_handler.handle_search_memories(scoped)


@router.post("/add", summary="Add memories to a granted cube", response_model=MemoryResponse)
def add_memories(
    add_req: APIADDRequest,
    scope: AgentScope = Depends(get_agent_scope),  # noqa: B008
):
    """Scoped `/product/add`.

    Omitting `writable_cube_ids` writes to exactly one cube. `CompositeCubeView`
    fans a write out to every cube it is handed, so an implicit multi-cube
    default would duplicate every memory across the fleet.
    """
    scoped = scope_add_request(add_req, scope)
    logger.info(
        "[AgentAPI] add principal=%s cubes=%s async=%s",
        scope.principal,
        scoped.writable_cube_ids,
        scoped.async_mode,
    )
    return _add_handler.handle_add_memories(scoped)


@router.post("/skills", summary="List skills in a granted cube", response_model=GetMemoryResponse)
def list_skills(
    req: GetMemoryRequest,
    scope: AgentScope = Depends(get_agent_scope),  # noqa: B008
):
    """List `SkillMemory` nodes from one readable cube.

    A plain listing rather than a search: an agent's system-prompt block needs
    the *catalogue* of available skills, and semantic search over a skill's
    description is the wrong retrieval for that.
    """
    if not scope.may_read(req.mem_cube_id):
        raise HTTPException(
            status_code=403,
            detail=f"Principal '{scope.principal}' has no read grant for cube '{req.mem_cube_id}'",
        )

    scoped = req.model_copy(
        update={
            "user_id": scope.user_id,
            "include_preference": False,
            "include_tool_memory": False,
            "include_skill_memory": True,
        }
    )
    return handlers.memory_handler.handle_get_memories(
        get_mem_req=scoped,
        naive_mem_cube=_naive_mem_cube,
    )


@router.post(
    "/promote_skill",
    summary="Copy a crystallised skill into a shared cube",
    response_model=MemoryResponse,
)
def promote_skill(
    add_req: APIADDRequest,
    scope: AgentScope = Depends(get_agent_scope),  # noqa: B008
):
    """Publish to a shared skill cube.

    Separate from `/agent/add` for the audit line and because the blast radius
    differs — every agent retrieves what lands here. The write grant does the
    actual gating: `scope_add_request` rejects a target outside
    `scope.writable`, so a principal that may write `agent:hermes` cannot
    promote unless it was *also* granted `shared:skills`.

    Unlike `/agent/add`, the target is required. Defaulting would fall back to
    `default_write_cube()` — the agent's own private cube — and silently turn a
    "publish this for everyone" call into a private note.
    """
    if not add_req.writable_cube_ids:
        raise HTTPException(
            status_code=400,
            detail=(
                "promote_skill requires an explicit writable_cube_ids naming the "
                "shared cube to publish into"
            ),
        )

    scoped = scope_add_request(add_req, scope)
    logger.info(
        "[AgentAPI] promote_skill principal=%s -> cubes=%s",
        scope.principal,
        scoped.writable_cube_ids,
    )
    return _add_handler.handle_add_memories(scoped)
