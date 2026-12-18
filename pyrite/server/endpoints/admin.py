"""Admin endpoints: stats, index sync, AI status, KB management, plugins."""

import logging
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import ValidationError as PydanticValidationError

from ...config import validate_kb_default_role
from ...exceptions import (
    ConfigError,
    KBNotFoundError,
    KBProtectedError,
    ValidationError,
    public_text,
)
from ...services.access_policy import ROLES, AccessPolicy, Action, AnyKB, ReadScope
from ...services.auth_service import AuthService
from ...services.embedding_worker import EmbeddingWorker
from ...services.ephemeral_service import EphemeralKBService, InvalidEphemeralKBNameError
from ...services.index_health import network_shape
from ...services.index_worker import IndexWorker
from ...services.kb_registry_service import KBRegistryService
from ...services.llm_service import LLMService
from ...services.llm_usage_service import LLMUsageService
from ...storage.index import IndexManager
from ...utils.kb_files import kb_path_for_caller, placed
from ..api import (
    get_access_policy,
    get_auth_service,
    get_embedding_worker,
    get_ephemeral_service,
    get_index_mgr,
    get_index_worker,
    get_kb_default_role_resolver,
    get_kb_registry,
    get_llm_service,
    get_llm_usage_service,
    limiter,
    requires_tier,
)
from ..authz import authorize, resolve_named_kb
from ..schemas import (
    AIStatusResponse,
    KBMetadataUpdateRequest,
    KBReindexResponse,
    StatsResponse,
    SyncResponse,
)

logger = logging.getLogger(__name__)


def _resolve_named_kb(
    request: Request, policy: AccessPolicy, name: str, *, require_folder: bool = True
) -> None:
    """The KB a route here names, through the one resolver (#952).

    These routes decide access inline (ADR-0037 theme 3c has not moved
    them), so nothing resolved the path's KB before the handler: the
    permissions routes answered 200 with no grants for an unknown name, and
    the admin-only KB routes each spelled their own 404. Resolved for the
    caller's read scope, an unknown, unreadable or shortname KB is 404
    ``KB_NOT_FOUND`` before any role is looked at.

    A KB whose folder is gone is ``KB_UNREADABLE`` (#2403), except for the
    routes that change only its registration (metadata, removal, grants,
    default role), which pass ``require_folder=False``: they read no file,
    and removing the KB is the way out of a gone folder.
    """
    resolve_named_kb(request, policy, name, require_folder=require_folder)


router = APIRouter(tags=["Admin"])


@router.get("/stats", response_model=StatsResponse)
@limiter.limit("100/minute")
def get_stats(
    request: Request,
    index_mgr: IndexManager = Depends(get_index_mgr),
    scope: ReadScope = Depends(authorize(Action.KB_READ, AnyKB)),
):
    """Get index statistics, over the KBs the caller may read."""
    stats = index_mgr.get_index_stats(kb_names=scope.as_set())
    return StatsResponse(**stats)


@router.post("/index/sync", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def sync_index(
    request: Request,
    wait: bool = False,
    kb: str | None = None,
    confirm: list[str] | None = Query(None),
    policy: AccessPolicy = Depends(get_access_policy),
    worker: IndexWorker = Depends(get_index_worker),
    index_mgr: IndexManager = Depends(get_index_mgr),
):
    """Sync the search index.

    By default submits a background job and returns immediately with a job_id.
    Pass ?wait=true to block until completion and return the legacy SyncResponse
    format with counts; ?kb= syncs that KB alone.

    ``confirm`` (repeated: ``?confirm=a&confirm=notes/b.md``; one empty value
    confirms every entry the sync added or changed) adds the ``confirm`` block
    ``pyrite index sync --confirm`` prints (``services.index_confirm``,
    #1691). It needs ``wait=true`` and ``kb``.
    """
    if confirm is not None:
        # A blank kb names no KB: refused before anything syncs, with the
        # one code every surface gives (#1747). (An absent kb is refused
        # below, as before.)
        from ...services.index_confirm import refuse_blank_confirm_kb

        refuse_blank_confirm_kb(kb)
    resolved = None
    if kb is not None:
        # Through the one resolver, for the caller: an unknown name is 404
        # KB_NOT_FOUND, as on the other admin KB routes. The confirm takes
        # this handle (T3-1, #1530).
        resolved = resolve_named_kb(request, policy, kb)
        kb = resolved.name if resolved is not None else None
    if confirm is not None:
        if not wait:
            raise ValidationError(
                "confirm needs wait=true: a confirm reads the sync, which a background job "
                "has not done yet"
            )
        if not kb:
            raise ValidationError("confirm needs kb: the KB the entries are in")
    if wait:
        result = index_mgr.sync_incremental(kb)

        # ADR-0035: a write enqueues instead of embedding, and this is one of
        # the two server paths that pay that debt back (the other is the
        # unconditional startup drain, which since the cold read no longer
        # rides on `prewarm_embeddings`). `wait=true` is the caller saying they will
        # block, so the drain is synchronous here; the fire-and-forget branch
        # below leaves the queue to startup or an explicit `pyrite index
        # embed`, because there is nobody left to wait for it.
        from ..api import _drain_embed_queue

        _drain_embed_queue(index_mgr.db, model_name=index_mgr.config.settings.embedding_model)

        # Broadcast WebSocket event
        from ..websocket import broadcast_event

        broadcast_event("kb_synced", entry_id="", kb_name="")

        if confirm is not None:
            from ...services.index_confirm import confirm_entries

            assert resolved is not None  # confirm without a kb is refused above
            result["confirm"] = confirm_entries(index_mgr, resolved, confirm, result)
        # What a network caller gets of the result (#1546, #1552), the confirm
        # block included: one place decides it.
        shaped = network_shape(result, [k.path for k in index_mgr.config.all_kbs()])
        response = SyncResponse(
            synced=True,
            added=result.get("added", 0),
            updated=result.get("updated", 0),
            removed=result.get("removed", 0),
            # Each skipped file named inside its KB (``network_shape``).
            skipped=shaped.get("skipped", []),
            unreadable_kbs=result.get("unreadable_kbs", []),
            # Unreadable folders and files are reported as counts.
            unreadable_folders=shaped["unreadable_folders"],
            unreadable_files=shaped["unreadable_files"],
        )
        if confirm is None:
            return response
        return {**response.model_dump(), "confirm": shaped["confirm"]}

    job_id = worker.submit_sync(kb)
    return {"job_id": job_id, "status": "submitted"}


@router.get("/index/jobs/{job_id}", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("100/minute")
def get_index_job(request: Request, job_id: str, worker: IndexWorker = Depends(get_index_worker)):
    """Get status of an index job."""
    job = worker.get_job(job_id)
    if not job:
        raise HTTPException(
            status_code=404, detail={"code": "NOT_FOUND", "message": f"Job '{job_id}' not found"}
        )
    return job


@router.get("/index/jobs", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("100/minute")
def list_index_jobs(request: Request, worker: IndexWorker = Depends(get_index_worker)):
    """List active index jobs."""
    return {"jobs": worker.get_active_jobs()}


@router.get("/ai/status", response_model=AIStatusResponse)
@limiter.limit("100/minute")
def ai_status(request: Request, llm: LLMService = Depends(get_llm_service)):
    """Return AI/LLM configuration status."""
    status = llm.status()
    return AIStatusResponse(**status)


# write tier: pings the provider with the operator's key (network + quota),
# and sits behind the same settings page as PUT /settings.
@router.post("/ai/test", dependencies=[Depends(requires_tier("write"))])
@limiter.limit("10/minute")
def ai_test_connection(request: Request, llm: LLMService = Depends(get_llm_service)):
    """Actually test the AI connection by pinging the provider."""
    return llm.test_connection()


@router.get("/usage/me")
@limiter.limit("60/minute")
def get_my_usage(
    request: Request,
    usage_svc: LLMUsageService = Depends(get_llm_usage_service),
):
    """Current user's LLM usage totals. Anonymous (auth disabled) users
    get the user_id=None bucket."""
    auth_user = getattr(request.state, "auth_user", None)
    user_id = auth_user["id"] if auth_user else None
    return usage_svc.get_usage(user_id)


@router.get("/admin/usage", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("60/minute")
def get_all_usage(
    request: Request,
    usage_svc: LLMUsageService = Depends(get_llm_usage_service),
):
    """Per-user LLM usage totals across all users (admin only)."""
    return {"users": usage_svc.get_all_usage()}


@router.get("/index/embed-status")
@limiter.limit("100/minute")
def embed_status(
    request: Request,
    worker: EmbeddingWorker = Depends(get_embedding_worker),
    scope: ReadScope = Depends(authorize(Action.KB_READ, AnyKB)),
):
    """Return embedding queue status over the KBs the caller may read."""
    return worker.get_status(kb_names=scope.as_set())


# =========================================================================
# KB Management
# =========================================================================


@router.post("/kbs", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def create_kb(
    request: Request,
    name: str = Body(...),
    path: str = Body(...),
    kb_type: str = Body("generic"),
    description: str = Body(""),
    ephemeral: bool = Body(False),
    ttl: int | None = Body(None),
    eph_svc: EphemeralKBService = Depends(get_ephemeral_service),
    registry: KBRegistryService = Depends(get_kb_registry),
):
    """Create a new knowledge base."""
    if ephemeral:
        try:
            kb = eph_svc.create_ephemeral_kb(name, ttl=ttl or 3600, description=description)
        except InvalidEphemeralKBNameError as e:
            raise HTTPException(
                status_code=400, detail={"code": "INVALID_KB_NAME", "message": public_text(e)}
            ) from None
        # The root is the local process's to see; REST is never local.
        return placed(
            {"created": True, "name": kb.name, "path": None, "ephemeral": True},
            "path",
            kb_path_for_caller(kb.path),
        )

    try:
        result = registry.add_kb(name=name, path=path, kb_type=kb_type, description=description)
    except ConfigError as e:
        # ConfigError fixes its public_message (its text may name a server
        # path); a subclass that says what conflicts (KB already exists)
        # shows its own.
        raise HTTPException(status_code=409, detail={"code": "CONFLICT", "message": public_text(e)})
    return {"created": True, **result}


def _parse_kb_metadata_update(body: Any) -> dict[str, Any]:
    """The fields a ``PUT /kbs/{name}`` body sets (and only those), or a
    ``VALIDATION_FAILED`` refusal naming what is wrong: an unknown key, a value
    of the wrong type, or a body that is not an object. Validated here, from
    the raw body, so the refusal has the documented shape rather than FastAPI's
    list. The ``kb_type`` null/blank rule is the registry's."""
    if body is None:
        return {}
    try:
        return KBMetadataUpdateRequest.model_validate(body, strict=True).model_dump(
            exclude_unset=True
        )
    except PydanticValidationError as e:
        problems = []
        for err in e.errors():
            field = ".".join(str(p) for p in err["loc"]) or "body"
            if err["type"] == "extra_forbidden":
                problems.append(f"unknown field '{field}'")
            else:
                problems.append(f"'{field}': {err['msg']}")
        raise ValidationError(
            "Invalid KB update: " + "; ".join(problems) + ". Accepted fields are description "
            "and kb_type; default_role is set at PUT /api/kbs/{name}/default-role."
        ) from None


@router.put("/kbs/{name}", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def update_kb(
    request: Request,
    name: str,
    body: Any = Body(None),
    registry: KBRegistryService = Depends(get_kb_registry),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """Update a knowledge base's metadata."""
    _resolve_named_kb(request, policy, name, require_folder=False)  # registration only
    updates = _parse_kb_metadata_update(body)
    try:
        result = registry.update_kb(name, **updates)
    except KBNotFoundError:
        raise HTTPException(
            status_code=404, detail={"code": "NOT_FOUND", "message": f"KB '{name}' not found"}
        )
    return {"updated": True, **result}


@router.delete("/kbs/{name}", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def delete_kb(
    request: Request,
    name: str,
    registry: KBRegistryService = Depends(get_kb_registry),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """Delete a knowledge base from the registry."""
    _resolve_named_kb(request, policy, name, require_folder=False)  # registration only
    try:
        registry.remove_kb(name)
    except KBNotFoundError:
        raise HTTPException(
            status_code=404, detail={"code": "NOT_FOUND", "message": f"KB '{name}' not found"}
        )
    except KBProtectedError as e:
        raise HTTPException(
            status_code=403, detail={"code": "PROTECTED", "message": public_text(e)}
        )
    return {"deleted": True, "name": name}


@router.post("/kbs/{name}/reindex", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("10/minute")
def reindex_kb(
    request: Request,
    name: str,
    registry: KBRegistryService = Depends(get_kb_registry),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """Reindex a specific knowledge base."""
    _resolve_named_kb(request, policy, name)
    try:
        result = registry.reindex_kb(name)
    except KBNotFoundError:
        raise HTTPException(
            status_code=404, detail={"code": "NOT_FOUND", "message": f"KB '{name}' not found"}
        )
    kb_config = registry.get_kb_config(name)
    roots = [kb_config.path] if kb_config is not None else []
    return KBReindexResponse(name=name, **network_shape(result, roots))


@router.post("/kbs/gc", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def gc_ephemeral_kbs(
    request: Request,
    eph_svc: EphemeralKBService = Depends(get_ephemeral_service),
):
    """Garbage-collect expired ephemeral KBs."""
    removed = eph_svc.gc_ephemeral_kbs()
    return {"removed": removed, "count": len(removed)}


# =============================================================================
# Ephemeral KB Admin
# =============================================================================


@router.get("/kbs/ephemeral", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def list_ephemeral_kbs(
    request: Request,
    eph_svc: EphemeralKBService = Depends(get_ephemeral_service),
):
    """List all active ephemeral KBs. Requires admin."""
    kbs = eph_svc.list_ephemeral_kbs()
    return {"ephemeral_kbs": kbs, "count": len(kbs)}


@router.delete("/kbs/ephemeral/{name}", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def force_expire_ephemeral_kb(
    request: Request,
    name: str,
    eph_svc: EphemeralKBService = Depends(get_ephemeral_service),
):
    """Force-expire a specific ephemeral KB. Requires admin."""
    ok = eph_svc.force_expire_kb(name)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Ephemeral KB '{name}' not found")
    return {"expired": True, "name": name}


# =============================================================================
# Ephemeral KB creation (authenticated users, not admin-only)
# =============================================================================


@router.post("/kbs/ephemeral")
@limiter.limit("10/minute")
def create_ephemeral_kb(
    request: Request,
    name: str | None = Body(None, embed=True),
    eph_svc: EphemeralKBService = Depends(get_ephemeral_service),
    auth_service: AuthService = Depends(get_auth_service),
):
    """Create an ephemeral KB for the current user."""
    auth_user = getattr(request.state, "auth_user", None)
    if not auth_user:
        raise HTTPException(status_code=401, detail="Authentication required")

    try:
        result = auth_service.create_user_ephemeral_kb(auth_user["id"], eph_svc, name=name)
    except InvalidEphemeralKBNameError as e:
        raise HTTPException(
            status_code=400, detail={"code": "INVALID_KB_NAME", "message": public_text(e)}
        ) from None
    except ValueError as e:
        raise HTTPException(status_code=403, detail=public_text(e))

    return {"created": True, **result}


# =============================================================================
# Per-KB Permission CRUD
# =============================================================================


@router.get("/kbs/{name}/permissions")
@limiter.limit("30/minute")
def list_kb_permissions(
    request: Request,
    name: str,
    auth_service: AuthService = Depends(get_auth_service),
    resolve_default: Callable[[str], str | None] = Depends(get_kb_default_role_resolver),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """List permission grants for a KB. Requires global admin or KB admin."""
    _resolve_named_kb(request, policy, name, require_folder=False)  # registration only
    auth_user = getattr(request.state, "auth_user", None)
    global_role = getattr(request.state, "api_role", None)

    if global_role != "admin":
        if not auth_user:
            raise HTTPException(status_code=403, detail="Admin access required")
        kb_default_role = resolve_default(name)
        effective = auth_service.get_kb_role(auth_user["id"], name, kb_default_role)
        if effective != "admin":
            raise HTTPException(status_code=403, detail="Admin access required for this KB")

    grants = auth_service.list_kb_permissions(name)
    return {"kb_name": name, "permissions": grants}


@router.post("/kbs/{name}/permissions")
@limiter.limit("30/minute")
def manage_kb_permission(
    request: Request,
    name: str,
    user_id: int = Body(...),
    role: str | None = Body(None),
    revoke: bool = Body(False),
    auth_service: AuthService = Depends(get_auth_service),
    resolve_default: Callable[[str], str | None] = Depends(get_kb_default_role_resolver),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """Grant or revoke a per-KB permission. Requires global admin or KB admin."""
    _resolve_named_kb(request, policy, name, require_folder=False)  # registration only
    auth_user = getattr(request.state, "auth_user", None)
    global_role = getattr(request.state, "api_role", None)

    if global_role != "admin":
        if not auth_user:
            raise HTTPException(status_code=403, detail="Admin access required")
        kb_default_role = resolve_default(name)
        effective = auth_service.get_kb_role(auth_user["id"], name, kb_default_role)
        if effective != "admin":
            raise HTTPException(status_code=403, detail="Admin access required for this KB")

    granted_by = auth_user["id"] if auth_user else None

    if revoke:
        ok = auth_service.revoke_kb_permission(user_id, name)
        if not ok:
            raise HTTPException(status_code=404, detail="Permission not found")
        return {"revoked": True, "user_id": user_id, "kb_name": name}

    if not role:
        raise HTTPException(status_code=400, detail="role is required when not revoking")

    try:
        auth_service.grant_kb_permission(user_id, name, role, granted_by)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=public_text(e))

    return {"granted": True, "user_id": user_id, "kb_name": name, "role": role}


@router.put("/kbs/{name}/default-role", dependencies=[Depends(requires_tier("admin"))])
@limiter.limit("30/minute")
def update_kb_default_role(
    request: Request,
    name: str,
    role: str | None = Body(..., embed=True),
    registry: KBRegistryService = Depends(get_kb_registry),
    policy: AccessPolicy = Depends(get_access_policy),
):
    """Update a KB's default access role. Requires admin."""
    _resolve_named_kb(request, policy, name, require_folder=False)  # registration only
    try:
        validate_kb_default_role(role, f"KB '{name}'")
    except ConfigError:
        raise HTTPException(
            status_code=400, detail="role must be 'none', 'read', 'write', or null"
        ) from None
    try:
        registry.update_kb(name, default_role=role)
    except KBNotFoundError as e:
        raise HTTPException(status_code=404, detail=public_text(e))
    return {"ok": True, "kb_name": name, "default_role": role}


# =============================================================================
# Plugin UI
# =============================================================================


def _plugin_tools_by_lowest_tier(registry, plugin) -> dict[str, tuple[dict, str]]:
    """The tools ``plugin`` serves, as ``{name: (tool, lowest tier)}``.

    Reads `PluginRegistry.mcp_tools_by_tier` at the top tier, which holds each
    tool once under the lowest tier it is registered at, and keeps the tools
    this plugin owns. A name the registry refused (a core name, or one an
    earlier plugin owns) is not listed.
    """
    if not hasattr(plugin, "get_mcp_tools"):
        return {}
    tools: dict[str, tuple[dict, str]] = registry.plugin_mcp_tools_by_tier(plugin.name, ROLES[-1])
    return tools


@router.get("/plugins")
@limiter.limit("100/minute")
def list_plugins(request: Request):
    """List installed plugins with capabilities."""
    from ...plugins import get_registry

    registry = get_registry()
    plugins = []
    for name in registry.list_plugins():
        plugin = registry.get_plugin(name)
        if not plugin:
            continue
        info: dict = {
            "name": name,
            "entry_types": [],
            "kb_types": [],
            "tools": [],
            "hooks": [],
            "has_cli": False,
        }
        try:
            if hasattr(plugin, "get_entry_types"):
                types = plugin.get_entry_types()
                if types:
                    info["entry_types"] = list(types.keys())
        except Exception:
            logger.warning("Failed to get entry types for plugin %s", name, exc_info=True)
        try:
            if hasattr(plugin, "get_kb_types"):
                kb_types = plugin.get_kb_types()
                if kb_types:
                    info["kb_types"] = kb_types
        except Exception:
            logger.warning("Failed to get kb types for plugin %s", name, exc_info=True)
        try:
            if hasattr(plugin, "get_cli_commands"):
                cmds = plugin.get_cli_commands()
                if cmds:
                    info["has_cli"] = True
        except Exception:
            logger.warning("Failed to get CLI commands for plugin %s", name, exc_info=True)
        try:
            if hasattr(plugin, "get_hooks"):
                hooks = plugin.get_hooks()
                if hooks:
                    info["hooks"] = list(hooks.keys())
        except Exception:
            logger.warning("Failed to get hooks for plugin %s", name, exc_info=True)
        try:
            info["tools"].extend(_plugin_tools_by_lowest_tier(registry, plugin))
        except Exception:
            logger.warning("Failed to get MCP tools for plugin %s", name, exc_info=True)
        plugins.append(info)
    return {"plugins": plugins, "total": len(plugins)}


@router.get("/plugins/{name}")
@limiter.limit("100/minute")
def get_plugin_detail(request: Request, name: str):
    """Get detailed plugin information."""
    from ...plugins import get_registry

    registry = get_registry()
    plugin = registry.get_plugin(name)
    if not plugin:
        raise HTTPException(
            status_code=404, detail={"code": "NOT_FOUND", "message": f"Plugin '{name}' not found"}
        )

    info: dict = {"name": name}

    try:
        if hasattr(plugin, "get_entry_types"):
            types = plugin.get_entry_types()
            info["entry_types"] = {k: str(v) for k, v in types.items()} if types else {}
    except Exception:
        logger.warning("Failed to get entry types for plugin %s", name, exc_info=True)
        info["entry_types"] = {}

    try:
        if hasattr(plugin, "get_kb_types"):
            info["kb_types"] = plugin.get_kb_types() or []
    except Exception:
        logger.warning("Failed to get kb types for plugin %s", name, exc_info=True)
        info["kb_types"] = []

    try:
        if hasattr(plugin, "get_hooks"):
            hooks = plugin.get_hooks()
            info["hooks"] = {k: len(v) for k, v in hooks.items()} if hooks else {}
    except Exception:
        logger.warning("Failed to get hooks for plugin %s", name, exc_info=True)
        info["hooks"] = {}

    tools_all: dict = {}
    try:
        for tool_name, (tool_def, tier) in _plugin_tools_by_lowest_tier(registry, plugin).items():
            tools_all[tool_name] = {
                "tier": tier,
                "description": tool_def.get("description", ""),
            }
    except Exception:
        logger.warning("Failed to get MCP tools for plugin %s", name, exc_info=True)
    info["tools"] = tools_all

    return info
