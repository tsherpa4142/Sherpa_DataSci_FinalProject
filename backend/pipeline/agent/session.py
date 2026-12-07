"""Agent chat sessions — in-memory cache with Postgres persistence."""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

import scan_store
import areas
import config
from fastapi import HTTPException
from agent.schemas import AgentSession, PendingClientTool, PendingConfirmation

_log = logging.getLogger(__name__)

_TTL_SECONDS = 3600
_sessions: dict[str, AgentSession] = {}
_DB_INITIALIZED: set[str] = set()


def _ensure_db() -> None:
    """Ensure session storage belongs to the selected area and refuse a missing or unusable schema."""
    schema = config.DATABASE_SCHEMA or areas.current_area().schema or "public"
    if schema in _DB_INITIALIZED:
        return
    try:
        con = scan_store.connect()
        try:
            exists = con.execute(
                "SELECT to_regclass(format('%%I.agent_sessions', %s::text)) AS name", (schema,),
            ).fetchone()["name"]
            if exists is not None:
                _DB_INITIALIZED.add(schema)
                return
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_sessions (
                    session_id TEXT PRIMARY KEY,
                    llm_messages JSONB NOT NULL DEFAULT '[]'::jsonb,
                    display_messages JSONB NOT NULL DEFAULT '[]'::jsonb,
                    pending_json JSONB,
                    pending_client_json JSONB,
                    cancelled BOOLEAN NOT NULL DEFAULT FALSE,
                    updated_at DOUBLE PRECISION NOT NULL
                )
                """
            )
            con.execute("ALTER TABLE agent_sessions ENABLE ROW LEVEL SECURITY")
            con.commit()
        finally:
            con.close()
        _DB_INITIALIZED.add(schema)
    except Exception as exc:  # noqa: BLE001
        # Do not continue: an absent area table could otherwise resolve to public.
        raise RuntimeError("Agent session storage unavailable for this area") from exc


def _session_to_row(session: AgentSession) -> tuple:
    """Convert a chat session into database-ready values, including unfinished actions."""
    return (
        session.session_id,
        json.dumps(session.llm_messages),
        json.dumps(session.messages),
        json.dumps(session.pending.model_dump()) if session.pending else None,
        json.dumps(session.pending_client_tool.model_dump()) if session.pending_client_tool else None,
        session.cancelled,
        time.time(),
    )


def _row_to_session(row: dict) -> AgentSession:
    """Reconstruct a chat session from stored JSON and bind it to the current area."""
    pending = row.get("pending_json")
    pending_client = row.get("pending_client_json")
    if isinstance(pending, str):
        pending = json.loads(pending)
    if isinstance(pending_client, str):
        pending_client = json.loads(pending_client)
    llm = row.get("llm_messages") or []
    display = row.get("display_messages") or []
    if isinstance(llm, str):
        llm = json.loads(llm)
    if isinstance(display, str):
        display = json.loads(display)
    return AgentSession(
        session_id=row["session_id"],
        area_slug=areas.current_area().slug,
        llm_messages=llm,
        messages=display,
        pending=PendingConfirmation(**pending) if pending else None,
        pending_client_tool=PendingClientTool(**pending_client) if pending_client else None,
        cancelled=bool(row.get("cancelled")),
    )


def _persist(session: AgentSession) -> None:
    """Save the current session in its area database; report persistence failures to the server log."""
    _ensure_db()
    try:
        con = scan_store.connect()
        try:
            con.execute(
                """
                INSERT INTO agent_sessions
                    (session_id, llm_messages, display_messages, pending_json,
                     pending_client_json, cancelled, updated_at)
                VALUES (%s, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s, %s)
                ON CONFLICT (session_id) DO UPDATE SET
                    llm_messages = EXCLUDED.llm_messages,
                    display_messages = EXCLUDED.display_messages,
                    pending_json = EXCLUDED.pending_json,
                    pending_client_json = EXCLUDED.pending_client_json,
                    cancelled = EXCLUDED.cancelled,
                    updated_at = EXCLUDED.updated_at
                """,
                _session_to_row(session),
            )
            con.commit()
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        _log.warning("agent session persist failed: %s", exc)


def _load_from_db(session_id: str) -> AgentSession | None:
    """Load a session from the current area database when it is absent from memory."""
    _ensure_db()
    try:
        con = scan_store.connect()
        try:
            row = con.execute(
                """
                SELECT session_id, llm_messages, display_messages, pending_json,
                       pending_client_json, cancelled, updated_at
                FROM agent_sessions WHERE session_id = %s
                """,
                (session_id,),
            ).fetchone()
        finally:
            con.close()
        if not row:
            return None
        return _row_to_session(row)
    except Exception as exc:  # noqa: BLE001
        _log.warning("agent session load failed: %s", exc)
        return None


def _prune() -> None:
    """Remove stale cached sessions so inactive conversations do not grow memory indefinitely."""
    now = time.time()
    stale = [
        sid
        for sid, s in _sessions.items()
        if s.llm_messages and now - (s.llm_messages[-1].get("_ts") or 0) > _TTL_SECONDS
    ]
    for sid in stale:
        _sessions.pop(sid, None)


def create_session() -> AgentSession:
    """Create a new chat identifier, bind it to the selected area, and save it."""
    _prune()
    sid = str(uuid.uuid4())
    session = AgentSession(session_id=sid, area_slug=areas.current_area().slug)
    _sessions[sid] = session
    _persist(session)
    return session


def get_session(session_id: str) -> AgentSession | None:
    """Find a session in memory or storage without returning a chat from another area."""
    session = _sessions.get(session_id)
    if session:
        return session if session.area_slug == areas.current_area().slug else None
    session = _load_from_db(session_id)
    if session:
        _sessions[session_id] = session
    return session


def get_or_create(session_id: str | None) -> AgentSession:
    """Resume the requested area-local conversation or create one; reject a cached cross-area session."""
    _prune()
    if session_id:
        cached = _sessions.get(session_id)
        if cached and cached.area_slug != areas.current_area().slug:
            raise HTTPException(409, "This chat belongs to another area; start a new chat")
        existing = get_session(session_id)
        if existing:
            return existing
        session = AgentSession(session_id=session_id, area_slug=areas.current_area().slug)
        _sessions[session_id] = session
        _persist(session)
        return session
    return create_session()


def delete_session(session_id: str) -> bool:
    """Remove a chat from its area database and local cache."""
    if not get_session(session_id):
        return False
    _sessions.pop(session_id, None)
    _ensure_db()
    try:
        con = scan_store.connect()
        try:
            cur = con.execute("DELETE FROM agent_sessions WHERE session_id = %s", (session_id,))
            con.commit()
            return cur.rowcount > 0
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return False


def save_session(session: AgentSession) -> None:
    """Persist updated messages and actions only if the session still belongs to the current area."""
    if session.area_slug != areas.current_area().slug:
        raise RuntimeError("Cannot save a chat into another area's database")
    _sessions[session.session_id] = session
    _persist(session)


def append_message(session_id: str, role: str, content: str | list) -> None:
    """Add a displayed conversation message with its timestamp, then save the session."""
    session = get_session(session_id)
    if not session:
        return
    session.messages.append({"role": role, "content": content, "_ts": time.time()})
    save_session(session)


def set_llm_messages(session_id: str, messages: list[dict]) -> None:
    """Save the provider-facing message history, which can differ from the displayed chat."""
    session = get_session(session_id)
    if not session:
        return
    session.llm_messages = messages
    save_session(session)


def get_llm_messages(session_id: str) -> list[dict]:
    """Return the saved provider-facing history or an empty history for an unknown session."""
    session = get_session(session_id)
    return list(session.llm_messages) if session else []


def set_pending(session_id: str, pending: PendingConfirmation | None) -> None:
    """Remember an operation waiting for approval so it can resume after the reviewer answers."""
    session = get_session(session_id)
    if session:
        session.pending = pending
        save_session(session)


def get_pending(session_id: str) -> PendingConfirmation | None:
    """Read the operation currently waiting for reviewer approval."""
    session = get_session(session_id)
    return session.pending if session else None


def clear_pending(session_id: str) -> None:
    """Clear a completed or rejected approval request from the session."""
    set_pending(session_id, None)


def set_pending_client_tool(session_id: str, pending: PendingClientTool | None) -> None:
    """Remember which browser action must finish before the model conversation can continue."""
    session = get_session(session_id)
    if session:
        session.pending_client_tool = pending
        save_session(session)


def get_pending_client_tool(session_id: str) -> PendingClientTool | None:
    """Read the browser action currently awaiting its result."""
    session = get_session(session_id)
    return session.pending_client_tool if session else None


def clear_pending_client_tool(session_id: str) -> None:
    """Remove the pending browser action after receiving its result."""
    set_pending_client_tool(session_id, None)


def cancel_session(session_id: str) -> bool:
    """Mark the conversation cancelled so the running tool loop can stop."""
    session = get_session(session_id)
    if not session:
        return False
    session.cancelled = True
    save_session(session)
    return True


def is_cancelled(session_id: str) -> bool:
    """Read the stop flag without starting or resuming a conversation."""
    session = get_session(session_id)
    return bool(session and session.cancelled)


def log_agent_event(session_id: str, event: str, **fields: Any) -> None:
    """Write an agent activity record using the same building audit trail as other actions."""
    _log.info("agent_event session=%s event=%s %s", session_id, event, fields)
