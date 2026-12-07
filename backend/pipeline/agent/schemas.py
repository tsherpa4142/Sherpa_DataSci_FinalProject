"""Pydantic models for the map assistant API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class AgentMapContext(BaseModel):
    """Describe the current area, tool, map bounds, selected buildings, and busy state."""
    areaSlug: str = "ann_arbor"
    mapTool: str = "single"
    scanCenter: list[float] | None = None
    scanRadiusM: float = 250.0
    plannedSquares: list[dict] = Field(default_factory=list)
    activeScanSquare: dict | None = None
    selectedDetectionIds: list[int] = Field(default_factory=list)
    focusedDetectionId: int | None = None
    viewportBbox: list[float] | None = None
    gridActiveCellId: str | None = None
    gridReviewEnabled: bool = False
    layerVisibility: dict = Field(default_factory=dict)
    queueLength: int = 0
    busy: bool = False
    stats: dict | None = None


class AgentChatRequest(BaseModel):
    """Validate a chat message together with its session and map snapshot."""
    session_id: str | None = None
    message: str
    map_context: AgentMapContext


class AgentConfirmRequest(BaseModel):
    """Represent the reviewer decision to approve or reject a proposed action."""
    approved: bool = True


class PendingConfirmation(BaseModel):
    """Keep a proposed action, its expected impact, and the ID used to answer it."""
    action_id: str
    tool: str
    tool_input: dict
    summary: str
    impact: dict = Field(default_factory=dict)
    created_at: float


class PendingClientTool(BaseModel):
    """Keep the browser action whose result is needed before continuing the chat."""
    tool_call_id: str
    tool: str
    tool_input: dict = Field(default_factory=dict)


class AgentSession(BaseModel):
    """Keep one area-bound conversation and any unfinished server or browser actions."""
    session_id: str
    area_slug: str = "ann_arbor"
    messages: list[dict] = Field(default_factory=list)
    llm_messages: list[dict] = Field(default_factory=list)
    pending: PendingConfirmation | None = None
    pending_client_tool: PendingClientTool | None = None
    cancelled: bool = False


class ToolResult(BaseModel):
    """Represent tool success, readable errors, map actions, and any required approval."""
    ok: bool = True
    data: dict = Field(default_factory=dict)
    error: str | None = None
    client_action: dict | None = None
    client_actions: list[dict] = Field(default_factory=list)
    requires_confirmation: PendingConfirmation | None = None
    deferred_client: bool = False


class AgentContinueRequest(BaseModel):
    """Validate the browser result used to resume a paused tool-calling conversation."""
    session_id: str
    tool_call_id: str
    map_context: AgentMapContext
    result: dict = Field(default_factory=dict)
