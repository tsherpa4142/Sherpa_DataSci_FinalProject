"""Fallback conversation adapter for the map assistant."""

from __future__ import annotations

import os
from typing import Any

from agent.llm import LLMTurn, ToolCall


class AnthropicAgentClient:
    """Translate provider responses into the shared conversation format."""
    def __init__(self) -> None:
        import anthropic

        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY is not set")
        self._client = anthropic.Anthropic()
        self.model = os.environ.get("AGENT_MODEL", "claude-sonnet-4-20250514")

    def complete(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: list[dict],
        max_tokens: int = 2048,
    ) -> LLMTurn:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            tools=tools,
            messages=messages,
        )
        turn = LLMTurn(stop=response.stop_reason or "end")
        for block in response.content:
            if block.type == "text":
                turn.text += block.text
            elif block.type == "tool_use":
                turn.tool_calls.append(
                    ToolCall(id=block.id, name=block.name, arguments=block.input or {})
                )
        if turn.tool_calls:
            turn.stop = "tool_use"
        return turn

    def stream_text_deltas(self, **kwargs: Any):
        turn = self.complete(**kwargs)
        if turn.text:
            yield turn.text, None
        yield "", turn
