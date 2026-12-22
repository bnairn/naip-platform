"""Private adapters for the two wire formats: reading tool calls and writing tool results.

Responses are read as objects or dicts (`openai` is never imported). Which adapter applies is decided by
`llm.backend.name`: "anthropic" is the Anthropic Messages shape, every other name (openrouter, openai, ollama)
is the OpenAI chat-completions shape.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


def get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: Any      # a dict (Anthropic `input`) or a JSON string (OpenAI `function.arguments`)


def parse_arguments(raw: Any) -> tuple[dict | None, str | None]:
    """(arguments, None) or (None, an error message for the model). Never echoes the value."""
    if isinstance(raw, (str, bytes, bytearray)):
        if not raw.strip():
            return {}, None
        try:
            raw = json.loads(raw)
        except ValueError:
            return None, "Invalid arguments: not valid JSON."
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, "Invalid arguments: expected a JSON object."
    return raw, None


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    content: str
    is_error: bool


@dataclass(frozen=True)
class ServerResult:
    name: str           # the server tool's name, from its `server_tool_use` block
    block_type: str     # e.g. "bash_code_execution_tool_result"
    ok: bool


def _is_error_result(block: Any) -> bool:
    """A server tool result whose content is an error object (`..._error` type or an `error_code`), not a
    result. A command that ran and exited non-zero is still a result."""
    if get(block, "is_error") is True:
        return True
    content = get(block, "content")
    if content is None or isinstance(content, (list, tuple, str)):
        return False
    kind = get(content, "type")
    return (isinstance(kind, str) and kind.endswith("error")) or get(content, "error_code") is not None


class AnthropicWire:
    name = "anthropic"
    truncated = frozenset({"max_tokens"})

    @staticmethod
    def is_pause(stop_reason: str | None) -> bool:
        return stop_reason == "pause_turn"

    @staticmethod
    def container_id(response: Any) -> str | None:
        """The code-execution container the response ran in, if any."""
        cid = get(get(response, "container"), "id")
        return str(cid) if cid else None

    @staticmethod
    def server_results(response: Any) -> list[ServerResult]:
        """One entry per server tool result block (`*_tool_result`), in order. Reads types and ids only."""
        blocks = get(response, "content") or []
        names = {get(b, "id"): get(b, "name") for b in blocks if get(b, "type") in ("server_tool_use", "mcp_tool_use")}
        out = []
        for b in blocks:
            kind = get(b, "type")
            if not isinstance(kind, str) or not kind.endswith("_tool_result"):
                continue
            name = names.get(get(b, "tool_use_id")) or kind.removesuffix("_tool_result")
            out.append(ServerResult(str(name), kind, not _is_error_result(b)))
        return out

    @staticmethod
    def tool_calls(response: Any) -> list[ToolCall]:
        return [ToolCall(str(get(b, "id")), str(get(b, "name")), get(b, "input"))
                for b in (get(response, "content") or []) if get(b, "type") == "tool_use"]

    @staticmethod
    def assistant_message(response: Any) -> dict:
        # Sent back unchanged: tool_use, server tool and thinking blocks must be preserved as returned.
        return {"role": "assistant", "content": get(response, "content")}

    @staticmethod
    def result_messages(results: list[ToolResult]) -> list[dict]:
        blocks = []
        for r in results:
            block: dict[str, Any] = {"type": "tool_result", "tool_use_id": r.call.id, "content": r.content}
            if r.is_error:
                block["is_error"] = True
            blocks.append(block)
        return [{"role": "user", "content": blocks}] if blocks else []

    @staticmethod
    def without_tools(specs: list[dict]) -> dict:
        # A conversation holding tool_use/tool_result blocks still declares the tools; tool_choice "none" means
        # the model can't call one.
        return {"tools": specs, "tool_choice": {"type": "none"}} if specs else {}


class OpenAIWire:
    name = "openai"
    truncated = frozenset({"length"})

    @staticmethod
    def is_pause(stop_reason: str | None) -> bool:
        return False

    @staticmethod
    def container_id(response: Any) -> str | None:
        return None

    @staticmethod
    def server_results(response: Any) -> list[ServerResult]:
        return []

    @staticmethod
    def _message(response: Any) -> Any:
        choices = get(response, "choices") or []
        return get(choices[0], "message") if choices else None

    @classmethod
    def tool_calls(cls, response: Any) -> list[ToolCall]:
        out = []
        for tc in get(cls._message(response), "tool_calls") or []:
            fn = get(tc, "function")
            out.append(ToolCall(str(get(tc, "id")), str(get(fn, "name")), get(fn, "arguments")))
        return out

    @classmethod
    def assistant_message(cls, response: Any) -> dict:
        msg: dict[str, Any] = {"role": "assistant", "content": get(cls._message(response), "content")}
        calls = cls.tool_calls(response)
        if calls:
            msg["tool_calls"] = [{"id": c.id, "type": "function", "function": {
                "name": c.name, "arguments": c.arguments if isinstance(c.arguments, str)
                else json.dumps(c.arguments)}} for c in calls]
        return msg

    @staticmethod
    def result_messages(results: list[ToolResult]) -> list[dict]:
        return [{"role": "tool", "tool_call_id": r.call.id, "content": r.content} for r in results]

    @staticmethod
    def without_tools(specs: list[dict]) -> dict:
        return {}
