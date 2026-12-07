"""Tests for agent continue flow and new workflow tools."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from agent.executor import execute_tool
from agent.schemas import AgentMapContext, PendingClientTool
from agent.session import clear_pending_client_tool, get_or_create, get_session, set_llm_messages, set_pending_client_tool


@pytest.fixture
def ctx() -> AgentMapContext:
    return AgentMapContext(
        areaSlug="ann_arbor",
        scanCenter=[42.30, -83.75],
        scanRadiusM=250.0,
        viewportBbox=[-83.8, 42.15, -83.7, 42.35],
        stats={"pending": 5, "confirmed": 10, "rejected": 2, "pctScanned": 40.0},
    )


def test_scan_viewport_deferred(ctx: AgentMapContext):
    result = execute_tool("scan_viewport", {}, ctx)
    assert result.ok
    assert result.deferred_client
    assert result.client_actions[-1]["action"] == "run_scan"


def test_resolve_place_known(ctx: AgentMapContext):
    result = execute_tool("resolve_place", {"name": "Central Campus"}, ctx)
    assert result.ok
    assert result.data["center"] == [42.2768, -83.7382]


def test_resolve_place_unknown(ctx: AgentMapContext):
    result = execute_tool("resolve_place", {"name": "Atlantis"}, ctx)
    assert not result.ok


def test_review_next_pending_empty(monkeypatch, ctx: AgentMapContext):
    monkeypatch.setattr(
        "agent.executor.scan_store",
        type(
            "M",
            (),
            {
                "connect": staticmethod(lambda: (_ for _ in ()).throw(AssertionError("no db"))),
            },
        ),
    )
    import agent.executor as ex

    def fake_summary(_tool_input):
        from agent.schemas import ToolResult

        return ToolResult(data={"count": 0, "next": []})

    monkeypatch.setattr(ex, "_get_pending_summary", fake_summary)
    result = execute_tool("review_next_pending", {}, ctx)
    assert result.ok
    assert result.data["status"] == "empty"


def test_continue_session_state(tmp_db):
    session = get_or_create("continue-test-session")
    set_llm_messages(
        session.session_id,
        [
            {"role": "user", "content": "scan here"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "scan_area", "arguments": "{}"},
                    }
                ],
            },
        ],
    )
    set_pending_client_tool(
        session.session_id,
        PendingClientTool(tool_call_id="call_1", tool="scan_area", tool_input={}),
    )
    loaded = get_session(session.session_id)
    assert loaded is not None
    assert loaded.pending_client_tool is not None
    assert loaded.pending_client_tool.tool_call_id == "call_1"
    clear_pending_client_tool(session.session_id)


def test_enrich_client_result(monkeypatch, ctx: AgentMapContext):
    from agent.router import _enrich_client_result

    monkeypatch.setattr(
        "agent.router.execute_tool",
        lambda name, _input, _ctx: __import__("agent.schemas", fromlist=["ToolResult"]).ToolResult(
            data={"stats": {"pending": 7, "confirmed": 3}}
        ),
    )
    out = _enrich_client_result({"ok": True, "count": 2}, ctx)
    assert out["stats"]["pending"] == 7
