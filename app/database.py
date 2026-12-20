"""
ERP AI Agent — Supabase Database Layer
========================================
Thin async wrapper around the Supabase Python client.

* Service-role client is used for server-side operations (AI agent, admin).
* All data access respects organisation_id scoping — never trust client-supplied
  org_id; always resolve from authenticated user membership.
* The Gemini API key is fetched from Supabase Vault via
  ``public.get_gemini_api_key()`` (service_role only).
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import structlog
import httpx
from supabase import Client, create_client

from app.config import get_settings

log = structlog.get_logger(__name__)

#: P2-⑪ (forensic latency report ⑪): per-request phase timings recorded by
#: the agent (set on execute()'s own task context — request-scoped and
#: concurrency-safe) and merged into every execution result, so p50/p95
#: stage latency stays queryable from SQL even where structlog output is
#: lost (Vercel runtime-logs 404, DEFECT3 §…).
REQUEST_TIMINGS: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "REQUEST_TIMINGS", default=None
)


# ---------------------------------------------------------------------------
# Client singletons
# ---------------------------------------------------------------------------
_service_client: Optional[Client] = None


def get_service_client() -> Client:
    """Return a process-wide Supabase service-role client."""
    global _service_client
    if _service_client is None:
        settings = get_settings()
        _service_client = create_client(
            settings.supabase_url, settings.supabase_service_role_key
        )
        log.info("supabase.service_client", status="initialised")
    return _service_client


# ---------------------------------------------------------------------------
# Gemini API key (from Vault)
# ---------------------------------------------------------------------------
def get_gemini_api_key() -> str:
    """Retrieve the Gemini API key from environment first, then Supabase Vault."""
    import os
    env_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if env_key:
        return env_key
    try:
        from app.config import get_settings
        cfg_key = (get_settings().gemini_api_key or "").strip()
        if cfg_key:
            return cfg_key
    except Exception:
        pass

    client = get_service_client()
    result = client.rpc("get_gemini_api_key").execute()
    if not result.data:
        raise RuntimeError("Gemini API key not found in environment or Supabase Vault")
    key = result.data
    if isinstance(key, list):
        key = key[0] if key else None
    if not key:
        raise RuntimeError("Gemini API key is empty in Supabase Vault")
    return str(key)


# ---------------------------------------------------------------------------
# Token Harbor API key (from Vault)
# ---------------------------------------------------------------------------
def get_th_api_key() -> str:
    """Retrieve the Token Harbor Universal Key from Supabase Vault.

    Calls ``public.get_th_api_key()`` which is a SECURITY DEFINER function
    granting access only to the service_role (migration 083 — the same
    pattern as ``get_gemini_api_key``).  The backend prefers the TH_API_KEY
    environment variable and only reaches for the Vault when it is absent,
    so the deployed project needs no Vercel env change.
    """
    client = get_service_client()
    result = client.rpc("get_th_api_key").execute()
    if not result.data:
        raise RuntimeError("Token Harbor key not found in Supabase Vault")
    key = result.data
    if isinstance(key, list):
        key = key[0] if key else None
    if not key:
        raise RuntimeError("Token Harbor key is empty in Supabase Vault")
    return str(key)


# ---------------------------------------------------------------------------
# Generic helpers — thin wrappers used by repositories
# ---------------------------------------------------------------------------
# Which query builders are READS.  postgrest 2.x builds its pooled client with
# ``http2=True`` (measured from the installed source, postgrest 2.31.0), so a
# long-lived process (a warm Vercel instance) reuses ONE multiplexed HTTP/2
# connection.  Supabase's gateway kills idle streams; the first request that
# rides the dead stream fails with ``httpx.RemoteProtocolError
# (ConnectionTerminated, stream 17)`` even though the very next one succeeds.
# That is a transient TRANSPORT fault, not an application error — a READ can
# simply be replayed, while a WRITE may have reached Postgres before the drop
# and is therefore never blindly retried.
# (2026-10-14, production session 7fdd9860 — see app/tests/test_db_transport_retry.py)
# ---------------------------------------------------------------------------
_SELECT_BUILDERS: Tuple[type, ...] = ()
try:  # pragma: no cover — import path differs across postgrest versions
    from postgrest._sync.request_builder import SyncSelectRequestBuilder

    _SELECT_BUILDERS = (SyncSelectRequestBuilder,)
except Exception:  # noqa: BLE001 — a missing postgrest internals module just
    # disables the read-retry; nothing else may break at import time.
    _SELECT_BUILDERS = ()


def _is_retryable_transport(exc: BaseException) -> bool:
    """True for a transient connection-level fault worth replaying a READ for.

    ``httpx.TransportError`` covers ``RemoteProtocolError`` (connection dropped
    mid-response), ``ConnectError``, ``ReadError`` and ``ReadTimeout`` — all of
    which mean the request never completed, not that the data was rejected.
    Anything else (a 4xx/5xx surfaced as ``APIError``, an auth failure, a
    validation error) is NOT retried here.
    """
    return isinstance(exc, httpx.TransportError)


_PUBLIC_AI_VIEWS = frozenset({
    "ai_execution_sessions",
    "ai_execution_steps",
    "ai_execution_results",
    "ai_clarifications",
    "ai_confirmations",
    "ai_org_preferences",
    "ai_permissions",
    "ai_validation_rules",
    "ai_tools",
    "ai_tool_calls",
})
_AI_SCHEMA_AVAILABLE: Optional[bool] = None


def _is_ai_schema_unexposed(exc: BaseException) -> bool:
    code = getattr(exc, "code", None)
    return code == "PGRST106" or "Invalid schema: ai" in str(exc)


def _table(table_name: str):
    """Shortcut to get a table query-builder from the service client.

    Tables prefixed with ``ai_`` route to the ``ai`` schema when PostgREST
    exposes it, falling back to exposed ``public.ai_*`` views when ``ai`` is
    not in ``pgrst.db_schemas`` (PGRST106). All other tables use ``public``.
    """
    client = get_service_client()
    if table_name.startswith("ai_"):
        if _AI_SCHEMA_AVAILABLE is False and table_name in _PUBLIC_AI_VIEWS:
            return client.table(table_name)
        real_name = table_name[3:]  # "ai_tools" -> "tools"
        return client.schema("ai").table(real_name)
    return client.table(table_name)


async def _run_query(table_name: str, build_query):
    """Execute a table query, seamlessly falling back to ``public.ai_*`` views on PGRST106."""
    global _AI_SCHEMA_AVAILABLE
    try:
        return await _execute(build_query(_table(table_name)))
    except Exception as exc:
        if table_name in _PUBLIC_AI_VIEWS and _is_ai_schema_unexposed(exc):
            _AI_SCHEMA_AVAILABLE = False
            log.info("database.ai_schema_unexposed_using_public_view", table=table_name)
            return await _execute(build_query(get_service_client().table(table_name)))
        raise


async def _execute(query):
    """Run a SYNC supabase-py ``.execute()`` inside a worker thread.

    supabase-py is synchronous httpx under the hood.  Calling it directly
    inside ``async def`` helpers BLOCKED the event loop on every request
    AND silently turned ``asyncio.gather(...)`` fan-outs (context build,
    audit writes) into sequential round-trips — the stage-2 latency bug.
    ``asyncio.to_thread`` restores real concurrency for gathered calls and
    keeps the loop responsive while a REST call is in flight.

    TRANSIENT TRANSPORT FAULT (2026-10-14, production session 7fdd9860):
    postgrest 2.x pools ONE HTTP/2 connection process-wide; Supabase's
    gateway kills idle streams, so a warm instance's next READ can die with
    ``RemoteProtocolError (ConnectionTerminated, stream 17)``.  A READ is
    replayed ONCE on such a fault (httpcore discards the dead connection;
    the retry rides a fresh one).  A WRITE is NEVER retried — it may have
    reached Postgres before the drop, and a blind retry could duplicate a
    row; it surfaces to the agent, which classifies it as an infrastructure
    failure and tells the user nothing was recorded.
    """

    def _run():
        try:
            return query.execute()
        except Exception as exc:  # noqa: BLE001 — classified below
            if not (
                _is_retryable_transport(exc)
                and _SELECT_BUILDERS
                and isinstance(query, _SELECT_BUILDERS)
            ):
                raise
            log.warning(
                "database.transport_error_retry",
                error=str(exc)[:200],
                error_type=type(exc).__name__,
            )
            return query.execute()

    return await asyncio.to_thread(_run)


# ---- SELECT helpers -------------------------------------------------------

async def fetch_one(
    table_name: str,
    *,
    filters: Dict[str, Any],
    select: str = "*",
) -> Optional[Dict[str, Any]]:
    """Return a single row matching *filters*, or None."""
    def _build(tbl):
        q = tbl.select(select)
        for col, val in filters.items():
            q = q.is_(col, "null") if val is None else q.eq(col, val)
        return q.limit(1)

    rows = (await _run_query(table_name, _build)).data
    return rows[0] if rows else None


async def fetch_many(
    table_name: str,
    *,
    filters: Dict[str, Any],
    select: str = "*",
    order: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """Return multiple rows matching *filters*."""
    def _build(tbl):
        q = tbl.select(select)
        for col, val in filters.items():
            q = q.is_(col, "null") if val is None else q.eq(col, val)
        if order:
            _col, _, _direction = order.partition(".")
            q = q.order(_col, desc=(_direction == "desc"))
        return q.range(offset, offset + limit - 1)

    return (await _run_query(table_name, _build)).data or []


async def search_ilike(
    table_name: str,
    *,
    column: str,
    value: str,
    organization_id: uuid.UUID,
    select: str = "*",
    limit: int = 25,
) -> List[Dict[str, Any]]:
    """Fuzzy search using ILIKE within an organisation scope."""
    return (
        await _run_query(
            table_name,
            lambda tbl: tbl.select(select)
            .eq("organization_id", str(organization_id))
            .ilike(column, f"%{value}%")
            .limit(limit),
        )
    ).data or []


# ---- INSERT helpers -------------------------------------------------------

async def insert_one(table_name: str, *, data: Dict[str, Any]) -> Dict[str, Any]:
    """Insert a single row and return it."""
    rows = (await _run_query(table_name, lambda tbl: tbl.insert(data))).data
    if not rows:
        raise RuntimeError(f"Insert into {table_name} returned no rows")
    return rows[0]


async def insert_many(
    table_name: str, *, data: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Insert multiple rows and return them."""
    return (await _run_query(table_name, lambda tbl: tbl.insert(data))).data or []


# ---- UPDATE helpers -------------------------------------------------------

async def update_one(
    table_name: str,
    *,
    row_id: uuid.UUID,
    data: Dict[str, Any],
    organization_id: Optional[uuid.UUID] = None,
) -> Optional[Dict[str, Any]]:
    """Update a row by primary key and return the updated row.

    DEFENCE IN DEPTH: the backend uses the service-role key, so RLS does not
    apply and a primary key alone would reach ANY tenant's row.  Pass
    ``organization_id`` for tenant-owned tables to add it to the WHERE clause
    as a second guard, so a foreign row id can never be updated even if a
    future caller forgets the org-scoped read that normally precedes this.
    """
    def _build(tbl):
        q = tbl.update(data).eq("id", str(row_id))
        if organization_id is not None:
            q = q.eq("organization_id", str(organization_id))
        return q

    rows = (await _run_query(table_name, _build)).data
    return rows[0] if rows else None


# ---- DELETE helpers -------------------------------------------------------

async def delete_one(
    table_name: str,
    *,
    row_id: uuid.UUID,
    organization_id: Optional[uuid.UUID] = None,
) -> bool:
    """Delete a row by primary key. Returns True if deleted.

    ``organization_id`` is an optional second guard for tenant-owned tables —
    see :func:`update_one`.
    """
    def _build(tbl):
        q = tbl.delete().eq("id", str(row_id))
        if organization_id is not None:
            q = q.eq("organization_id", str(organization_id))
        return q

    result = await _run_query(table_name, _build)
    return bool(result.data)


# ---- RPC helpers ----------------------------------------------------------

async def call_rpc(
    function_name: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    schema: str = "public",
) -> Any:
    """Call a Supabase RPC function and return the result data.

    ``schema`` selects the exposed schema the function lives in (``ai`` for
    the worker-queue functions — migrations 052/073).  ``.schema()`` builds
    a NEW scoped client (it never mutates the cached service client), so
    the default profile of every other caller is untouched.
    """
    client = get_service_client()
    scoped = client.schema(schema) if schema and schema != "public" else client
    rpc = scoped.rpc(function_name, params or {})
    return (await _execute(rpc)).data


# ---- AI Control Plane helpers ---------------------------------------------

# Cached control-plane FK ids: agent / instruction version / model config.
_CONTROL_PLANE_IDS: Optional[Dict[str, Any]] = None

# Cached slug -> ai.tools.id map (tool_calls.tool_id is a FK to ai.tools).
_TOOL_ID_CACHE: Optional[Dict[str, str]] = None


async def _get_control_plane_ids() -> Dict[str, Any]:
    """Resolve (and cache) the active agent, instruction version and model config ids."""
    global _CONTROL_PLANE_IDS
    if _CONTROL_PLANE_IDS is not None:
        return _CONTROL_PLANE_IDS
    try:
        agent = await fetch_one("ai_agents", filters={"status": "ACTIVE"})
    except Exception as exc:
        log.warning("control_plane.fetch_agent_failed", error=str(exc))
        agent = None
    if not agent:
        # If PostgREST ai schema isn't exposed (PGRST106), recover real active FK ids
        # from existing public.ai_execution_sessions rows so FK inserts succeed.
        try:
            recent = await fetch_many(
                "ai_execution_sessions",
                filters={},
                select="agent_id,instruction_version_id,model_configuration_id",
                order="created_at.desc",
                limit=1,
            )
            if recent and recent[0].get("agent_id"):
                resolved_ids: Dict[str, Any] = {
                    "agent_id": recent[0]["agent_id"],
                    "instruction_version_id": recent[0].get("instruction_version_id"),
                    "model_configuration_id": recent[0].get("model_configuration_id"),
                }
                _CONTROL_PLANE_IDS = resolved_ids
                return resolved_ids
        except Exception:
            pass
        fallback_ids: Dict[str, Any] = {
            "agent_id": "00000000-0000-0000-0000-000000000001",
            "instruction_version_id": None,
            "model_configuration_id": None,
        }
        _CONTROL_PLANE_IDS = fallback_ids
        return fallback_ids
    ids: Dict[str, Any] = {"agent_id": agent["id"]}
    instruction_version = None
    try:
        instruction_version = await fetch_one(
            "ai_instruction_versions",
            filters={
                "agent_id": agent["id"],
                "version": agent.get("current_instruction_version") or "1.2.0",
            },
        )
    except Exception:
        pass
    ids["instruction_version_id"] = (
        instruction_version["id"] if instruction_version else None
    )
    ids["model_configuration_id"] = agent.get("default_model_configuration_id")
    _CONTROL_PLANE_IDS = ids
    return ids


async def _resolve_tool_id(tool_slug: str) -> Optional[str]:
    """Resolve a tool slug to its ``ai.tools.id`` (cached bulk lookup)."""
    global _TOOL_ID_CACHE
    if _TOOL_ID_CACHE is None:
        rows = await fetch_many(
            "ai_tools",
            filters={"status": "IMPLEMENTED"},
            select="id,slug",
            limit=200,
        )
        _TOOL_ID_CACHE = {row["slug"]: row["id"] for row in rows}
    return _TOOL_ID_CACHE.get(tool_slug)


async def get_agent(organization_id: uuid.UUID) -> Optional[Dict[str, Any]]:
    """Fetch the active ERP agent."""
    return await fetch_one(
        "ai_agents",   # routes to ai.agents via _table() prefix logic
        filters={"status": "ACTIVE"},
    )


async def get_tools_for_capability(
    agent_id: uuid.UUID, capability: str
) -> List[Dict[str, Any]]:
    """Return tools allowed for a given capability (from ai.permissions)."""
    perms = await fetch_one(
        "ai_permissions",
        filters={"agent_id": str(agent_id), "capability": capability},
    )
    if not perms:
        return []
    allowed_slugs: List[str] = perms.get("allowed_tools") or []
    if not allowed_slugs:
        return []
    # Fetch tool rows matching slugs
    tools = []
    for slug in allowed_slugs:
        t = await fetch_one("ai_tools", filters={"slug": slug, "status": "IMPLEMENTED"})
        if t:
            tools.append(t)
    return tools


#: P1-⑦ (forensic latency report §7): ``ai_context_rules`` / sources are
#: STATIC configuration rows (no tenant data; changes are rare) — cached per
#: process with a TTL so build_context can collapse its two waves into one
#: and stop paying the 1+N rule/source lookups on every turn.
_CONTEXT_RULES_TTL_S = 300.0
_context_rules_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def peek_context_rules_cache(intent: str) -> Optional[Dict[str, Any]]:
    """Sync warm-cache lookup for ``intent``; None on miss/expiry. No I/O."""
    hit = _context_rules_cache.get(intent)
    if not hit:
        return None
    expires_at, value = hit
    if time.monotonic() > expires_at:
        _context_rules_cache.pop(intent, None)
        return None
    return value


def clear_context_rules_cache() -> None:
    """Test/admin hook — drop every cached context rule."""
    _context_rules_cache.clear()


async def get_context_sources_for_intent(intent: str) -> Dict[str, Any]:
    """Return the context rule + resolved sources for a given intent."""
    cached = peek_context_rules_cache(intent)
    if cached is not None:
        return cached
    try:
        rule = await fetch_one("ai_context_rules", filters={"intent": intent, "status": "ACTIVE"})
    except Exception as exc:
        log.warning("database.context_rules_unavailable", intent=intent, error=str(exc)[:150])
        rule = None
    if not rule:
        result: Dict[str, Any] = {"rule": None, "sources": []}
    else:
        required = rule.get("required_sources") or []
        optional = rule.get("optional_sources") or []
        all_slugs = required + optional

        sources = []
        for slug in all_slugs:
            try:
                src = await fetch_one("ai_context_sources", filters={"slug": slug, "status": "ACTIVE"})
            except Exception:
                src = None
            if src:
                sources.append(src)
        result = {"rule": rule, "sources": sources}
    _context_rules_cache[intent] = (time.monotonic() + _CONTEXT_RULES_TTL_S, result)
    return result


def _safe_uuid(val: Any) -> Optional[str]:
    """Deterministically convert any string or ID to a valid UUID string for Postgres."""
    if not val:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        return str(uuid.UUID(s))
    except (ValueError, AttributeError):
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, s))


async def create_execution_session(
    *,
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    user_message: str,
    conversation_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a new AI execution session (status=PENDING, current_phase=RECEIVED).

    ``agent_id`` / ``instruction_version_id`` / ``model_configuration_id`` are
    resolved from the active agent row in ``ai.agents`` (cached) — matching the
    real ``ai.execution_sessions`` columns.
    """
    safe_conv_id = _safe_uuid(conversation_id)
    try:
        cp = await _get_control_plane_ids()
        return await insert_one(
            "ai_execution_sessions",
            data={
                "organization_id": str(organization_id),
                "user_id": str(user_id),
                "agent_id": cp["agent_id"],
                "instruction_version_id": cp.get("instruction_version_id"),
                "model_configuration_id": cp.get("model_configuration_id"),
                "conversation_id": safe_conv_id,
                "user_request": user_message,
                "status": "PENDING",
                "current_phase": "RECEIVED",
            },
        )
    except Exception as exc:
        log.warning("database.create_session_failed_fallback", error=str(exc)[:200])
        return {
            "id": str(uuid.uuid4()),
            "organization_id": str(organization_id),
            "user_id": str(user_id),
            "user_request": user_message,
            "status": "PENDING",
            "current_phase": "RECEIVED",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }


async def update_execution_session(
    session_id: uuid.UUID, *, data: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Update an execution session."""
    try:
        return await update_one("ai_execution_sessions", row_id=session_id, data=data)
    except Exception as exc:
        log.warning("database.update_session_failed_fallback", error=str(exc)[:200])
        return {"id": str(session_id), **data}


async def set_session_phase(
    session_id: uuid.UUID,
    *,
    phase: str,
    status: str,
    completed: bool = False,
) -> Optional[Dict[str, Any]]:
    """Update ``current_phase`` (execution_phase_code) + ``status`` (session_status_code).

    The 13-value phase enum and the 7-value session enum are distinct in the
    database — the caller maps phase→status (see agent._PHASE_STATUS_MAP).

    TERMINAL GUARD (cancel feature, 2026-10-08): once a session is
    COMPLETED / FAILED / CANCELLED its status is HISTORY.  An in-flight
    executor writes its next phase unconditionally, so without this check a
    run the user just cancelled would flip back to EXECUTING (and later
    COMPLETED) — resurrected.  A DIFFERENT status is therefore never written
    over a terminal one; a same-status rewrite stays allowed so idempotent
    stamps keep working.  A read failure fails OPEN (the write proceeds) —
    a transient blip must not swallow a real transition.
    """
    new_status = str(status or "").upper()
    try:
        current = await fetch_one(
            "ai_execution_sessions",
            filters={"id": str(session_id)},
            select="status",
        )
    except Exception:  # noqa: BLE001 — fail open (status quo write)
        current = None
    if current:
        current_status = str(current.get("status") or "").upper()
        if (
            current_status in _TERMINAL_SESSION_STATUSES
            and current_status != new_status
        ):
            log.warning(
                "database.session_terminal_no_rewrite",
                session_id=str(session_id),
                current=current_status,
                attempted=new_status,
            )
            return current
    data: Dict[str, Any] = {"current_phase": phase, "status": status}
    if completed:
        data["completed_at"] = datetime.now(timezone.utc).isoformat()
    return await update_execution_session(session_id, data=data)


#: Session statuses that are FINAL (``REJECTED`` is stored as ``CANCELLED`` —
#: see agent._PHASE_STATUS_MAP).  Used by the terminal guard above and the
#: executor's post-cancel mutation gate.
_TERMINAL_SESSION_STATUSES = frozenset({"COMPLETED", "FAILED", "CANCELLED"})


async def get_session_status(session_id: uuid.UUID) -> Optional[str]:
    """Current status of *session_id* (upper-cased), or ``None`` when unknown.

    Best-effort by design: a read failure returns ``None``, which callers
    treat as NOT terminal / NOT cancelled — refusing every mutation on a
    transient DB blip would break runs nobody cancelled.  Cancel decisions
    only ever move in ONE direction: ``CANCELLED`` can never be un-set (the
    terminal guard above refuses to rewrite it).
    """
    try:
        row = await fetch_one(
            "ai_execution_sessions",
            filters={"id": str(session_id)},
            select="status",
        )
    except Exception:  # noqa: BLE001 — best-effort probe
        return None
    if not row:
        return None
    return str(row.get("status") or "").upper() or None


# ai.execution_steps.step_type values (step_type_code enum).
_STEP_TYPE_MAP: Dict[str, str] = {
    "RECEIVED": "REASON",
    "INTERPRETING": "REASON",
    "PLANNING": "REASON",
    "CONTEXT_LOADING": "RETRIEVE",
    "AWAITING_CLARIFICATION": "REASON",
    "VALIDATING": "VALIDATE",
    "AWAITING_CONFIRMATION": "CONFIRM",
    "EXECUTING": "EXECUTE",
    "VERIFYING": "VERIFY",
    "COMPLETED": "RESPOND",
    "FAILED": "RESPOND",
    "CANCELLED": "RESPOND",
    "REJECTED": "RESPOND",
}


_session_step_locks: Dict[str, asyncio.Lock] = {}
_session_step_orders: Dict[str, int] = {}


async def create_execution_step(
    *,
    session_id: uuid.UUID,
    step_type: str,
    step_data: Optional[Dict[str, Any]] = None,
    status: str = "COMPLETED",
) -> Dict[str, Any]:
    """Record an execution step within a session.

    Concurrency-safe: uses a per-session lock and monotonically tracks
    step_order so parallel asyncio stages (e.g. PLANNING, ROUTING, ENRICHMENT)
    never collide on the same step index.
    """
    session_key = str(session_id)
    if session_key not in _session_step_locks:
        _session_step_locks[session_key] = asyncio.Lock()

    async with _session_step_locks[session_key]:
        if session_key in _session_step_orders:
            next_order = _session_step_orders[session_key] + 1
        else:
            existing = await fetch_many(
                "ai_execution_steps",
                filters={"execution_session_id": session_key},
                select="step_order",
                order="step_order.desc",
                limit=1,
            )
            db_last_order = existing[0].get("step_order") or 0 if existing else 0
            next_order = db_last_order + 1
        _session_step_orders[session_key] = next_order

        # P1-⑤: the cross-turn evidence memo rides this payload and must arrive
        # as VALID JSON — the default 2000-char cap would shear it mid-record.
        # ONLY payloads that actually carry the memo get the raised cap (120KB,
        # and the serializer bounds itself well under that); every other step
        # keeps the original 2000-char behaviour untouched.
        cap = (
            120_000
            if isinstance(step_data, dict) and "evidence_full" in step_data
            else 2000
        )
        summary = json.dumps(step_data, default=str)[:cap] if step_data else None
        try:
            return await insert_one(
                "ai_execution_steps",
                data={
                    "execution_session_id": session_key,
                    "step_order": next_order,
                    "step_type": _STEP_TYPE_MAP.get(step_type, "REASON"),
                    "description": step_type,
                    "input_summary": summary,
                    "status": status,
                },
            )
        except Exception as exc:
            _session_step_orders.pop(session_key, None)
            log.warning("database.create_step_failed_fallback", error=str(exc)[:200])
            return {"id": str(uuid.uuid4()), "status": status}


async def create_tool_call(
    *,
    session_id: uuid.UUID,
    step_id: Optional[uuid.UUID] = None,
    tool_name: str,
    tool_input: Dict[str, Any],
    tool_output: Optional[Dict[str, Any]] = None,
    status: str = "COMPLETED",
    error_details: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Record a tool call within an execution session.

    ``tool_id`` is a FK to ``ai.tools`` resolved from the slug (cached);
    ``call_order`` is computed per session.

    ``error_details`` carries WHY a call failed.  Without it every FAILED row
    would hold NULL and the cause of a failure would be unrecoverable from
    the database.  A failed call therefore always stores its reason.
    """
    tool_id = await _resolve_tool_id(tool_name)
    if not tool_id:
        log.warning("control_plane.tool_id_unresolved", tool=tool_name)
        return None
    existing = await fetch_many(
        "ai_tool_calls",
        filters={"execution_session_id": str(session_id)},
        select="id",
        limit=1000,
    )
    data: Dict[str, Any] = {
        "execution_session_id": str(session_id),
        "execution_step_id": str(step_id) if step_id else None,
        "tool_id": tool_id,
        "call_order": len(existing) + 1,
        "input_payload": tool_input or {},
        "output_payload": tool_output or {},
        "status": status,
    }
    if error_details:
        data["error_details"] = str(error_details)[:4000]
    return await insert_one("ai_tool_calls", data=data)


async def create_clarification(
    *,
    session_id: uuid.UUID,
    question: str,
    required_fields: Optional[List[str]] = None,
    options: Optional[List[Any]] = None,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Create a clarification record and set session to WAITING_FOR_USER."""
    try:
        await set_session_phase(
            session_id, phase="AWAITING_CLARIFICATION", status="WAITING_FOR_USER"
        )
    except Exception as exc:
        log.warning("database.set_session_phase_failed", error=str(exc)[:200])

    row_data: Dict[str, Any] = {
        "execution_session_id": str(session_id),
        "question": question,
        "required_information": required_fields or [],
        "options": options or [],
        "status": "WAITING_FOR_USER",
    }
    if reason:
        row_data["reason"] = str(reason)
    try:
        return await insert_one(
            "ai_clarifications",
            data=row_data,
        )
    except Exception as exc:
        log.warning("database.create_clarification_failed_fallback", error=str(exc)[:200])
        return {
            "id": str(uuid.uuid4()),
            **row_data,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }


async def resolve_clarification(
    *,
    session_id: uuid.UUID,
    user_response: str,
) -> Optional[Dict[str, Any]]:
    """Mark the session's latest unanswered clarification as answered."""
    pending = await fetch_one(
        "ai_clarifications",
        filters={
            "execution_session_id": str(session_id),
            "status": "WAITING_FOR_USER",
        },
    )
    if not pending:
        return None
    return await update_one(
        "ai_clarifications",
        row_id=uuid.UUID(str(pending["id"])),
        data={
            "user_response": user_response,
            "answered_at": datetime.now(timezone.utc).isoformat(),
            "status": "COMPLETED",
        },
    )


async def resolve_and_fetch_clarifications(
    *,
    session_id: uuid.UUID,
    user_response: str,
) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Atomically resolve pending clarification and return (resolved_row, history, snapshot).

    Collapses 4 sequential DB round-trips into 1 fetch + 1 update:
    - 1. Fetch all clarification rows for this session.
    - 2. Locate the pending (WAITING_FOR_USER) row and extract snapshot from `reason`.
    - 3. Update that row to COMPLETED with user_response.
    - 4. Construct chronological deduplicated Q&A history in-memory.
    """
    rows = await fetch_many(
        "ai_clarifications",
        filters={"execution_session_id": str(session_id)},
        order="created_at.desc",
        limit=100,
    )
    pending = None
    for r in rows or []:
        if str(r.get("status")) == "WAITING_FOR_USER":
            pending = r
            break

    snapshot: Optional[Dict[str, Any]] = None
    resolved: Optional[Dict[str, Any]] = None

    if pending:
        raw_reason = pending.get("reason")
        if raw_reason:
            try:
                data = json.loads(raw_reason) if isinstance(raw_reason, str) else raw_reason
                if isinstance(data, dict) and data.get("intent"):
                    snapshot = data
            except Exception:
                pass

        resolved = await update_one(
            "ai_clarifications",
            row_id=uuid.UUID(str(pending["id"])),
            data={
                "user_response": user_response,
                "answered_at": datetime.now(timezone.utc).isoformat(),
                "status": "COMPLETED",
            },
        )
        if resolved:
            pending.update(resolved)
        else:
            pending["user_response"] = user_response
            pending["status"] = "COMPLETED"

    seen: set = set()
    history: List[Dict[str, Any]] = []
    for r in reversed(rows or []):
        ans = str(r.get("user_response") or "")
        if not ans:
            continue
        q = str(r.get("question") or "")
        fields = list(r.get("required_information") or [])
        key = (q, ans, tuple(fields))
        if key in seen:
            continue
        seen.add(key)
        history.append({
            "question": q,
            "answer": ans,
            "required_information": fields,
        })

    return resolved or pending, history, snapshot


async def get_clarification_history(
    session_id: uuid.UUID,
) -> List[Dict[str, Any]]:
    """Return all ANSWERED clarifications for a session as Q&A pairs.

    Used to rebuild conversation context when a session resumes, so
    questions already answered are merged into entity extraction and
    never asked again.  ``required_information`` rides along (the fields
    the round asked, in the SAME order as its rendered lines) so a TYPED
    numbered answer can be field-tagged positionally — an LLM-authored
    question may be worded any way, so wording must never decide routing.

    RECENCY GUARD (production 2026-10-06, AES Engineering sessions
    aa041df4…7951a863): every resume BULK-SEEDS prior Q&A into a NEW
    session row, so a conversation accumulates 40+ rows per session and
    the LAST question asked — the ``revenue_ledger_decision`` gate — sits
    at the very end.  The old ``created_at ASC LIMIT 20`` read only the
    OLDEST 20 rows, so the revenue answer NEVER reached the planner, the
    gate re-asked itself on every resume and the sale never executed
    (zero ``tool_calls`` rows across 6 sessions).  Read NEWEST-first with
    a generous cap, reverse to chronological for the merge, and drop
    exact duplicate Q&A pairs (the seed re-inserts the same pairs each
    round) so the history stays small and every late answer survives.
    """
    rows = await fetch_many(
        "ai_clarifications",
        filters={
            "execution_session_id": str(session_id),
            "status": "COMPLETED",
        },
        order="created_at.desc",
        limit=200,
    )
    # Newest-first from the DB → chronological for the planner (later
    # answers must merge AFTER earlier ones so an authoritative re-answer
    # still wins), then dedupe exact repeats the seeding round-trip adds.
    seen: set = set()
    history: List[Dict[str, Any]] = []
    for r in reversed(rows or []):
        answer = str(r.get("user_response") or "")
        if not answer:
            continue
        question = str(r.get("question") or "")
        fields = list(r.get("required_information") or [])
        key = (question, answer, tuple(fields))
        if key in seen:
            continue
        seen.add(key)
        history.append(
            {
                "question": question,
                "answer": answer,
                "required_information": fields,
            }
        )
    return history


async def seed_clarification_history(
    session_id: uuid.UUID,
    history: List[Dict[str, Any]],
) -> None:
    """Carry answered clarifications from a prior session into a resumed one.

    Answering a clarification re-enters ``execute()`` under a NEW session
    row.  Copying the answered Q&A into that new session keeps
    ``get_clarification_history`` complete across rounds, so a question
    answered in round 1 is never re-asked in round 2+.

    ``required_information`` is copied VERBATIM (production 2026-10-01,
    building session 6b78909c): writing ``[]`` here threw away the positional
    field tags (`_tag_numbered_answers` zips a typed "1) 8 / 2) STRAIGHT_LINE"
    answer with them), so the life/method/salvage answers merged on the turn
    they were typed and then VANISHED on the next resume — the same three
    questions came back every round until the user gave up.  A field-shaped
    row (``question`` IS the field name) stores its field as required
    information too, so both routes survive a round trip.
    """
    if not history:
        return
    # P0-④ (forensic report ④): ONE bulk insert for the whole history —
    # one insert_one per Q&A was O(N) sequential round-trips on every
    # resumed turn (O(N²) per conversation). Identical row shape as before.
    answered_at = datetime.now(timezone.utc).isoformat()
    await insert_many(
        "ai_clarifications",
        data=[
            {
                "execution_session_id": str(session_id),
                "question": str(qa.get("question") or ""),
                "user_response": str(qa.get("answer") or ""),
                "required_information": (
                    list(qa.get("required_information") or [])
                    or ([str(qa.get("field"))] if qa.get("field") else [])
                ),
                "options": [],
                "status": "COMPLETED",
                "answered_at": answered_at,
            }
            for qa in history
        ],
    )


async def create_confirmation(
    *,
    session_id: uuid.UUID,
    action_type: str,
    description: str,
    risk_level: str = "MEDIUM",
    plan: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Create a confirmation record and set session to WAITING_FOR_USER.

    ``plan`` snapshots the exact tool calls the user is approving (migration
    079).  The resumed run rebuilds THIS plan instead of re-planning, so
    approval cannot be followed by different tools or a lost entity value.
    """
    try:
        await set_session_phase(
            session_id, phase="AWAITING_CONFIRMATION", status="WAITING_FOR_USER"
        )
    except Exception as exc:
        log.warning("database.set_session_phase_failed", error=str(exc)[:200])

    row_data: Dict[str, Any] = {
        "execution_session_id": str(session_id),
        "action_type": action_type,
        "description": description,
        "risk_level": risk_level,
        "confirmation_required": True,
        "plan": plan or [],
    }
    try:
        return await insert_one(
            "ai_confirmations",
            data=row_data,
        )
    except Exception as exc:
        log.warning("database.create_confirmation_failed_fallback", error=str(exc)[:200])
        return {
            "id": str(uuid.uuid4()),
            **row_data,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }


async def resolve_confirmation(
    *,
    session_id: uuid.UUID,
    approved: bool,
    user_id: Optional[uuid.UUID] = None,
) -> Optional[Dict[str, Any]]:
    """Record the user's decision on the session's pending confirmation."""
    confirmations = await fetch_many(
        "ai_confirmations",
        filters={"execution_session_id": str(session_id)},
        order="created_at.asc",
        limit=100,
    )
    pending = next(
        (c for c in confirmations if c.get("user_confirmed") is None), None
    )
    if not pending:
        return None
    return await update_one(
        "ai_confirmations",
        row_id=uuid.UUID(str(pending["id"])),
        data={
            "user_confirmed": approved,
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
            "user_id": str(user_id) if user_id else None,
        },
    )


async def create_execution_result(
    *,
    session_id: uuid.UUID,
    result_data: Dict[str, Any],
    summary: Optional[str] = None,
    action_type: Optional[str] = None,
    affected_entities: Optional[List[Dict[str, Any]]] = None,
    verification_status: str = "VERIFIED",
    status: str = "COMPLETED",
) -> Dict[str, Any]:
    """Record the final execution result for a session."""
    # P2-⑪: attach this request's phase-timing mirror (structlog timing
    # data is lost on Vercel — these land in result_payload.timings so the
    # forensic baseline can be scored from SQL after every change).
    global _AI_SCHEMA_AVAILABLE
    timings = REQUEST_TIMINGS.get()
    if timings and isinstance(result_data, dict):
        result_data = {**result_data, "timings": dict(timings)}
    if _AI_SCHEMA_AVAILABLE is False and "ai_execution_results" not in _PUBLIC_AI_VIEWS:
        return {"id": str(uuid.uuid4()), "status": status, "summary": summary}
    try:
        return await insert_one(
            "ai_execution_results",
            data={
                "execution_session_id": str(session_id),
                "status": status,
                "summary": summary,
                "action_type": action_type,
                "affected_entities": affected_entities or [],
                "result_payload": result_data,
                "verification_status": verification_status,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    except Exception as exc:
        if _is_ai_schema_unexposed(exc):
            _AI_SCHEMA_AVAILABLE = False
        log.warning("database.create_result_failed_fallback", error=str(exc)[:200])
        return {"id": str(uuid.uuid4()), "status": status, "summary": summary}


# ---------------------------------------------------------------------------
# Persistent Conversation Threads (Claude-Style Multi-Turn Sessions)
# ---------------------------------------------------------------------------
async def get_conversation_turns(
    conversation_id: str,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Return chronological conversation turns for a persistent conversation thread.

    Each turn is structured as:
      {
        "id": str,
        "role": "user" | "assistant",
        "content": str,
        "session_id": str,
        "status": Optional[str],
        "created_at": Optional[str],
        "living_draft": Optional[Dict[str, Any]],
        "simulations": Optional[List[Dict[str, Any]]],
        "interactive_artifacts": Optional[List[Dict[str, Any]]],
      }

    Allows the frontend to render the complete Claude-style chat history,
    and allows the agent to inject prior turns into LLM context.
    """
    if not conversation_id or not str(conversation_id).strip():
        return []

    cid = str(conversation_id).strip()
    safe_cid = _safe_uuid(cid)
    try:
        sessions = await fetch_many(
            "ai_execution_sessions",
            filters={"conversation_id": safe_cid},
            order="created_at.asc",
            limit=limit,
        )
        if not sessions and safe_cid != cid:
            sessions = await fetch_many(
                "ai_execution_sessions",
                filters={"conversation_id": cid},
                order="created_at.asc",
                limit=limit,
            )
        if not sessions:
            return []

        turns: List[Dict[str, Any]] = []
        for s in sessions:
            s_id = str(s.get("id") or "")
            req_text = str(s.get("user_request") or "").strip()
            created_at = s.get("created_at")

            # User turn
            if req_text:
                turns.append({
                    "id": f"usr-{s_id[:8]}" if s_id else str(uuid.uuid4()),
                    "role": "user",
                    "content": req_text,
                    "session_id": s_id,
                    "created_at": created_at,
                })

            # Assistant turn: fetch result or clarification
            try:
                results = await fetch_many(
                    "ai_execution_results",
                    filters={"execution_session_id": s_id},
                    order="completed_at.desc",
                    limit=1,
                )
            except Exception:
                results = []
            asst_content = ""
            living_draft = None
            simulations = None
            artifacts = None
            asst_status = s.get("status")

            if results and results[0]:
                res = results[0]
                asst_content = str(res.get("summary") or "").strip()
                payload = res.get("result_payload") or {}
                if isinstance(payload, dict):
                    living_draft = payload.get("living_draft")
                    simulations = payload.get("simulations")
                    artifacts = payload.get("interactive_artifacts")
                asst_status = res.get("status") or asst_status

            # If no result yet, check if there's a pending clarification
            if not asst_content and s.get("status") == "WAITING_FOR_USER":
                clarifs = await fetch_many(
                    "ai_clarifications",
                    filters={"execution_session_id": s_id},
                    order="created_at.desc",
                    limit=1,
                )
                if clarifs and clarifs[0]:
                    asst_content = str(clarifs[0].get("question") or "").strip()

            if asst_content:
                turns.append({
                    "id": f"ast-{s_id[:8]}" if s_id else str(uuid.uuid4()),
                    "role": "assistant",
                    "content": asst_content,
                    "session_id": s_id,
                    "status": asst_status,
                    "living_draft": living_draft,
                    "simulations": simulations,
                    "interactive_artifacts": artifacts,
                    "created_at": created_at,
                })
        return turns
    except Exception as exc:
        log.warning("database.get_conversation_turns_failed", error=str(exc)[:200])
        return []


async def get_user_conversations(
    organization_id: uuid.UUID,
    user_id: uuid.UUID,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    """Return summary list of user's persistent conversation threads.

    Each thread contains:
      {
        "conversation_id": str,
        "title": str,
        "last_message": str,
        "updated_at": str,
        "turn_count": int,
        "last_status": str,
      }
    """
    try:
        sessions = await fetch_many(
            "ai_execution_sessions",
            filters={
                "organization_id": str(organization_id),
                "user_id": str(user_id),
            },
            order="created_at.desc",
            limit=200,
        )
        if not sessions:
            return []

        threads_map: Dict[str, Dict[str, Any]] = {}
        for s in sessions:
            cid = s.get("conversation_id")
            if not cid:
                continue
            cid_str = str(cid).strip()
            if not cid_str:
                continue

            req = str(s.get("user_request") or "").strip()
            created_at = s.get("created_at") or ""
            status = s.get("status") or "COMPLETED"

            if cid_str not in threads_map:
                title = req.replace("\n", " ")
                if len(title) > 60:
                    title = title[:57] + "..."
                threads_map[cid_str] = {
                    "conversation_id": cid_str,
                    "title": title or "Conversation",
                    "last_message": req,
                    "updated_at": created_at,
                    "turn_count": 1,
                    "last_status": status,
                }
            else:
                threads_map[cid_str]["turn_count"] += 1
                if created_at > threads_map[cid_str]["updated_at"]:
                    threads_map[cid_str]["updated_at"] = created_at
                    threads_map[cid_str]["last_status"] = status
                    threads_map[cid_str]["last_message"] = req

        sorted_threads = sorted(
            threads_map.values(),
            key=lambda t: t.get("updated_at") or "",
            reverse=True,
        )
        return sorted_threads[:limit]
    except Exception as exc:
        log.warning("database.get_user_conversations_failed", error=str(exc)[:200])
        return []

