"""Provider-agnostic LLM adapter for the Ann Arbor Footprints agent."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Iterator


@dataclass
class ToolCall:
    """Represent one provider-requested operation and the arguments needed to run it."""
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMTurn:
    """Represent a model response, its visible text, and any requested operations."""
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    stop: str = "end"


def to_openai_tools(definitions: list[dict]) -> list[dict]:
    """Convert shared tool definitions to the chat completions format."""
    return [
        {
            "type": "function",
            "function": {
                "name": d["name"],
                "description": d["description"],
                "parameters": d["input_schema"],
            },
        }
        for d in definitions
    ]


class OpenAIAgentClient:
    """Send chat completions with function calling."""

    def __init__(self) -> None:
        from openai import OpenAI

        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Set the map assistant provider key in the root .env file.")
        self._client = OpenAI(api_key=api_key)
        self.model = os.environ.get("OPENAI_MODEL", "gpt-5.6")

    def complete(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: list[dict],
        max_tokens: int = 2048,
    ) -> LLMTurn:
        oai_messages: list[dict] = [{"role": "system", "content": system}, *messages]
        response = self._client.chat.completions.create(
            model=self.model,
            messages=oai_messages,
            tools=to_openai_tools(tools),
            tool_choice="auto",
            max_tokens=max_tokens,
        )
        choice = response.choices[0]
        msg = choice.message
        turn = LLMTurn(text=msg.content or "", stop=choice.finish_reason or "stop")
        if msg.tool_calls:
            for tc in msg.tool_calls:
                args: dict[str, Any] = {}
                if tc.function.arguments:
                    try:
                        args = json.loads(tc.function.arguments)
                    except json.JSONDecodeError:
                        args = {}
                turn.tool_calls.append(
                    ToolCall(id=tc.id, name=tc.function.name, arguments=args)
                )
            turn.stop = "tool_use"
        return turn

    def stream_text_deltas(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: list[dict],
        max_tokens: int = 2048,
    ) -> Iterator[tuple[str, LLMTurn | None]]:
        """Yield (delta_text, final_turn). Final turn is yielded once at end with None delta."""
        oai_messages: list[dict] = [{"role": "system", "content": system}, *messages]
        stream = self._client.chat.completions.create(
            model=self.model,
            messages=oai_messages,
            tools=to_openai_tools(tools),
            tool_choice="auto",
            max_tokens=max_tokens,
            stream=True,
        )

        text_parts: list[str] = []
        tool_calls_acc: dict[int, dict] = {}
        finish_reason = "stop"

        for chunk in stream:
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            finish_reason = choice.finish_reason or finish_reason
            delta = choice.delta
            if delta.content:
                text_parts.append(delta.content)
                yield delta.content, None
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = tc.index
                    acc = tool_calls_acc.setdefault(
                        idx, {"id": "", "name": "", "arguments": ""}
                    )
                    if tc.id:
                        acc["id"] = tc.id
                    if tc.function and tc.function.name:
                        acc["name"] = tc.function.name
                    if tc.function and tc.function.arguments:
                        acc["arguments"] += tc.function.arguments

        tool_calls: list[ToolCall] = []
        for acc in tool_calls_acc.values():
            args: dict[str, Any] = {}
            if acc["arguments"]:
                try:
                    args = json.loads(acc["arguments"])
                except json.JSONDecodeError:
                    args = {}
            tool_calls.append(ToolCall(id=acc["id"], name=acc["name"], arguments=args))

        turn = LLMTurn(
            text="".join(text_parts),
            tool_calls=tool_calls,
            stop="tool_use" if tool_calls else finish_reason,
        )
        yield "", turn


def get_llm_client():
    """Select the first configured conversation provider."""
    if os.environ.get("OPENAI_API_KEY", "").strip():
        return OpenAIAgentClient()
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        from agent.llm_anthropic import AnthropicAgentClient

        return AnthropicAgentClient()
    raise RuntimeError(
        "Set a map assistant provider key in the root .env file. The available settings are in .env.example."
    )
