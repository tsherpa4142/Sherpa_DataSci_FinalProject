"""FastAPI routes for the Ann Arbor Footprints map assistant."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Iterator

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import api_security
from agent.executor import execute_tool
from agent.llm import LLMTurn, get_llm_client
from agent.prompts import build_system_prompt
from agent.schemas import AgentChatRequest, AgentContinueRequest, AgentMapContext, PendingClientTool
from agent.session import (
    append_message,
    cancel_session,
    clear_pending,
    clear_pending_client_tool,
    delete_session,
    get_or_create,
    get_pending_client_tool,
    get_session,
    is_cancelled,
    log_agent_event,
    save_session,
    set_llm_messages,
    set_pending,
    set_pending_client_tool,
)
from agent.tools import TOOL_DEFINITIONS

router = APIRouter(prefix="/api/agent", tags=["agent"])
_log = logging.getLogger(__name__)

MAX_TOOL_TURNS = int(os.environ.get("AGENT_MAX_TOOL_TURNS", "10"))
MAX_TOKENS = int(os.environ.get("AGENT_MAX_TOKENS_PER_TURN", "2048"))
COMPLEX_TOOLS = frozenset({"scan_multiple_squares", "get_coverage_remaining", "scan_viewport"})

PROTECTED = [Depends(api_security.require_api_key_strict)]
# Same tier review_api uses for mutating routes: agent tools can erase, merge and
# import, so they need the mutation rate limit and body cap too (see SECURITY.md).
MUTATING = [
    *PROTECTED,
    Depends(api_security.rate_limit_mutation),
    Depends(api_security.limit_request_body),
]


def _sse(event: str, data: dict) -> str:
    """Format one named event for the browser streaming connection."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


class AgentConfirmBody(BaseModel):
    """Validate the map context sent when answering an agent approval request."""
    approved: bool = True
    map_context: AgentMapContext


def _pick_model(tool_names: list[str]) -> str:
    """Choose the configured model for the request and its expected tool complexity."""
    default_model = os.environ.get("OPENAI_MODEL", "gpt-5.6")
    complex_model = os.environ.get("OPENAI_MODEL_COMPLEX", "").strip() or default_model
    if len(tool_names) > 1 or any(t in COMPLEX_TOOLS for t in tool_names):
        return complex_model
    return default_model


def _append_assistant_message(session_id: str, turn: LLMTurn, messages: list[dict]) -> None:
    """Keep the provider response in the saved conversation, including tool calls."""
    if turn.tool_calls:
        messages.append(
            {
                "role": "assistant",
                "content": turn.text or None,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in turn.tool_calls
                ],
            }
        )
    elif turn.text:
        messages.append({"role": "assistant", "content": turn.text})
        append_message(session_id, "assistant", turn.text)


def _enrich_client_result(result: dict, ctx: AgentMapContext) -> dict:
    """Merge fresh detection stats into a completed client tool result."""
    if not result.get("ok"):
        return result
    try:
        stats_result = execute_tool("get_detection_stats", {"light": True}, ctx)
        if stats_result.ok:
            stats = stats_result.data.get("stats") or stats_result.data
            result["stats"] = stats
    except Exception:  # noqa: BLE001
        pass
    return result


def _run_agent_loop(
    session_id: str,
    ctx: AgentMapContext,
    messages: list[dict],
) -> Iterator[str]:
    """Stream model responses and tools until the turn finishes, stops, or awaits reviewer/browser input."""
    try:
        client = get_llm_client()
    except RuntimeError as exc:
        yield _sse("error", {"message": str(exc)})
        yield _sse("done", {"sessionId": session_id})
        return

    system = build_system_prompt(ctx)

    for _turn in range(MAX_TOOL_TURNS):
        if is_cancelled(session_id):
            yield _sse("error", {"message": "cancelled"})
            break

        tool_names: list[str] = []
        try:
            turn: LLMTurn | None = None
            pending_tools = [
                m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")
            ]
            if pending_tools:
                last = pending_tools[-1]
                tool_names = [
                    tc.get("function", {}).get("name", "")
                    for tc in last.get("tool_calls", [])
                ]
            if hasattr(client, "model"):
                client.model = _pick_model(tool_names)

            for delta, final in client.stream_text_deltas(
                system=system,
                messages=messages,
                tools=TOOL_DEFINITIONS,
                max_tokens=MAX_TOKENS,
            ):
                if delta:
                    yield _sse("assistant_delta", {"text": delta})
                if final is not None:
                    turn = final
            if turn is None:
                yield _sse("error", {"message": "LLM returned no response"})
                break
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"message": str(exc)})
            yield _sse("done", {"sessionId": session_id})
            return

        _append_assistant_message(session_id, turn, messages)

        if turn.stop != "tool_use" or not turn.tool_calls:
            set_llm_messages(session_id, messages)
            break

        for tu in turn.tool_calls:
            t0 = time.time()
            yield _sse("tool_start", {"tool": tu.name, "label": tu.name.replace("_", " ")})
            # Early progress so the UI can show activity before execute_tool returns
            # (sync tools block the generator; mid-flight on_progress is flushed after).
            yield _sse(
                "tool_progress",
                {"tool": tu.name, "phase": "running"},
            )
            progress_events: list[dict] = []

            def on_progress(tool: str, phase: str, detail: dict) -> None:
                progress_events.append({"tool": tool, "phase": phase, **detail})

            result = execute_tool(tu.name, tu.arguments or {}, ctx, on_progress=on_progress)
            for pe in progress_events:
                yield _sse("tool_progress", pe)

            if result.requires_confirmation:
                set_pending(session_id, result.requires_confirmation)
                yield _sse(
                    "confirmation_required",
                    {"confirmation": result.requires_confirmation.model_dump()},
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tu.id,
                        "content": json.dumps(
                            {
                                "status": "awaiting_confirmation",
                                "summary": result.requires_confirmation.summary,
                            }
                        ),
                    }
                )
                set_llm_messages(session_id, messages)
                yield _sse("done", {"sessionId": session_id})
                return

            if result.deferred_client:
                yield _sse(
                    "tool_progress",
                    {
                        "tool": tu.name,
                        "phase": "started",
                        "detail": "Scan handed to map — may take a few minutes",
                    },
                )
                if result.client_actions:
                    for ca in result.client_actions:
                        yield _sse(
                            "client_action",
                            {**ca, "tool_call_id": tu.id},
                        )
                elif result.client_action:
                    yield _sse(
                        "client_action",
                        {**result.client_action, "tool_call_id": tu.id},
                    )
                set_pending_client_tool(
                    session_id,
                    PendingClientTool(
                        tool_call_id=tu.id,
                        tool=tu.name,
                        tool_input=tu.arguments or {},
                    ),
                )
                set_llm_messages(session_id, messages)
                log_agent_event(session_id, "awaiting_client", tool=tu.name, tool_call_id=tu.id)
                yield _sse(
                    "awaiting_client",
                    {
                        "tool_call_id": tu.id,
                        "tool": tu.name,
                        "session_id": session_id,
                    },
                )
                yield _sse("done", {"sessionId": session_id})
                return

            if result.client_actions:
                for ca in result.client_actions:
                    yield _sse("client_action", ca)
            elif result.client_action:
                yield _sse("client_action", result.client_action)

            payload = result.data if result.ok else {"error": result.error}
            yield _sse(
                "tool_result",
                {"tool": tu.name, "ok": result.ok, "result": payload},
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tu.id,
                    "content": json.dumps(payload),
                }
            )
            log_agent_event(
                session_id,
                "tool_done",
                tool=tu.name,
                ok=result.ok,
                duration_ms=int((time.time() - t0) * 1000),
            )

        set_llm_messages(session_id, messages)

    yield _sse("done", {"sessionId": session_id})


def _apply_map_area(ctx: AgentMapContext) -> None:
    """Reject stale map context instead of switching schemas mid-operation."""
    import areas

    slug = (ctx.areaSlug or "").strip().lower()
    if slug != areas.current_area().slug:
        raise HTTPException(409, "Map area changed; refresh the map and start a new chat")


def _run_agent_turn(
    session_id: str,
    user_message: str,
    ctx: AgentMapContext,
) -> Iterator[str]:
    """Start a validated conversation turn with its current map context."""
    session = get_session(session_id)
    if not session:
        yield _sse("error", {"message": "session not found"})
        yield _sse("done", {"sessionId": session_id})
        return

    _apply_map_area(ctx)
    append_message(session_id, "user", user_message)
    messages = list(session.llm_messages)
    messages.append({"role": "user", "content": user_message, "_ts": time.time()})
    yield from _run_agent_loop(session_id, ctx, messages)


def _continue_after_client_tool(
    session_id: str,
    tool_call_id: str,
    client_result: dict,
    ctx: AgentMapContext,
) -> Iterator[str]:
    """Feed a completed browser operation back to the conversation and resume its tool loop."""
    session = get_session(session_id)
    if not session:
        yield _sse("error", {"message": "session not found"})
        yield _sse("done", {"sessionId": session_id})
        return

    pending = get_pending_client_tool(session_id)
    if not pending or pending.tool_call_id != tool_call_id:
        yield _sse("error", {"message": "no matching pending client tool"})
        yield _sse("done", {"sessionId": session_id})
        return

    payload = _enrich_client_result(dict(client_result), ctx)
    messages = list(session.llm_messages)
    messages.append(
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": json.dumps(payload),
        }
    )
    clear_pending_client_tool(session_id)
    session.cancelled = False
    save_session(session)

    _apply_map_area(ctx)
    yield _sse("tool_result", {"tool": pending.tool, "ok": payload.get("ok", True), "result": payload})
    log_agent_event(
        session_id,
        "client_tool_done",
        tool=pending.tool,
        ok=payload.get("ok"),
    )
    yield from _run_agent_loop(session_id, ctx, messages)


@router.post("/chat", dependencies=PROTECTED)
async def agent_chat(body: AgentChatRequest):
    """Stream an agent turn as Server-Sent Events."""
    _apply_map_area(body.map_context)
    session = get_or_create(body.session_id)
    session.cancelled = False
    save_session(session)

    def stream():
        try:
            yield from _run_agent_turn(session.session_id, body.message, body.map_context)
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"message": str(exc)})
            yield _sse("done", {"sessionId": session.session_id})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/continue", dependencies=PROTECTED)
async def agent_continue(body: AgentContinueRequest):
    """Resume agent turn after a deferred client tool completes."""
    _apply_map_area(body.map_context)
    session = get_session(body.session_id)
    if not session:
        raise HTTPException(404, "unknown session")

    def stream():
        try:
            yield from _continue_after_client_tool(
                body.session_id,
                body.tool_call_id,
                body.result,
                body.map_context,
            )
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"message": str(exc)})
            yield _sse("done", {"sessionId": body.session_id})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/session/{session_id}", dependencies=PROTECTED)
def get_agent_session(session_id: str) -> dict:
    """Return the area-local saved chat state for restoring the browser panel."""
    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "unknown session")
    return {
        "session_id": session.session_id,
        "messages": session.messages,
        "pending_client_tool": (
            session.pending_client_tool.model_dump() if session.pending_client_tool else None
        ),
    }


@router.delete("/session/{session_id}", dependencies=PROTECTED)
def remove_agent_session(session_id: str) -> dict:
    """Delete the requested area-local conversation."""
    if not delete_session(session_id):
        raise HTTPException(404, "unknown session")
    return {"status": "deleted", "session_id": session_id}


class ToolInvokeRequest(BaseModel):
    """Validate a direct debug tool call without requiring a model conversation."""
    tool: str
    input: dict = {}
    map_context: AgentMapContext


@router.post("/tools/invoke", dependencies=MUTATING)
def invoke_tool(body: ToolInvokeRequest) -> dict:
    """Debug endpoint: invoke a single tool without the LLM."""
    _apply_map_area(body.map_context)
    result = execute_tool(body.tool, body.input, body.map_context)
    if result.requires_confirmation:
        return {
            "ok": True,
            "requires_confirmation": result.requires_confirmation.model_dump(),
        }
    return {
        "ok": result.ok,
        "data": result.data,
        "error": result.error,
        "client_action": result.client_action,
        "client_actions": result.client_actions or None,
        "deferred_client": result.deferred_client,
    }


@router.post("/confirm/{action_id}", dependencies=MUTATING)
def confirm_action(action_id: str, body: AgentConfirmBody):
    """Execute or reject a pending destructive tool."""
    from agent.session import _sessions
    import areas

    _apply_map_area(body.map_context)

    target_session = None
    pending = None
    for sid, sess in _sessions.items():
        if (sess.area_slug == areas.current_area().slug
                and sess.pending and sess.pending.action_id == action_id):
            target_session = sid
            pending = sess.pending
            break
    if not pending or not target_session:
        raise HTTPException(404, "unknown or expired confirmation")

    if not body.approved:
        clear_pending(target_session)
        return {"status": "cancelled"}

    clear_pending(target_session)
    result = execute_tool(
        pending.tool,
        pending.tool_input,
        body.map_context,
        skip_confirmation=True,
    )

    def stream():
        if result.deferred_client:
            if result.client_actions:
                for ca in result.client_actions:
                    yield _sse("client_action", {**ca, "tool_call_id": action_id})
            yield _sse(
                "awaiting_client",
                {
                    "tool_call_id": action_id,
                    "tool": pending.tool,
                    "session_id": target_session,
                },
            )
            yield _sse("done", {"sessionId": target_session})
            return
        if result.client_actions:
            for ca in result.client_actions:
                yield _sse("client_action", ca)
        elif result.client_action:
            yield _sse("client_action", result.client_action)
        yield _sse(
            "tool_result",
            {"tool": pending.tool, "result": result.data if result.ok else {"error": result.error}},
        )
        yield _sse("assistant_delta", {"text": f"Done: {pending.summary}"})
        yield _sse("done", {"sessionId": target_session})

    return StreamingResponse(stream(), media_type="text/event-stream")


@router.post("/cancel/{session_id}", dependencies=PROTECTED)
def agent_cancel(session_id: str) -> dict:
    """Cancel an in-flight agent turn."""
    if not cancel_session(session_id):
        raise HTTPException(404, "unknown session")
    return {"status": "cancelled", "session_id": session_id}
