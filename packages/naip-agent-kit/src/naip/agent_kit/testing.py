"""FakeLLM: a real naip-llm `LLM` over a scripted backend, for offline tests of an app's tool wiring.

    llm = FakeLLM([Reply(calls=[Call("search_work", {"query": "q3"})]), Reply("Here is what I found.")],
                  backend="openai")
    result = Agent(llm, tools).run([{"role": "user", "content": "..."}])
    llm.requests        # every request: {"method": "call" | "stream", "messages", "tools", "tool_choice", ...}

On the Anthropic shape a reply can also carry server tool blocks and a container, for code-execution runs:
`Reply("ran it", server=[ServerCall("bash_code_execution", "bash_code_execution_tool_result")], container="c1")`.

`backend="anthropic"` gives Anthropic Messages-shaped responses; any other name (openai, openrouter, ollama) gives
OpenAI chat-completions-shaped ones. Because it is a real `LLM`, naip-llm's own policy applies: a refusal raises
`Refused`, and truncation raises unless the caller passes `raise_on_truncation=False`. An exception in the script
is raised by the backend (e.g. `ModelUnavailable(...)`, `BudgetExceeded(...)`).
"""

from __future__ import annotations

import copy
import itertools
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from naip.llm import LLM, Raw
from naip.llm.backends import STOP_OK, STOP_REFUSED, STOP_TRUNCATED


@dataclass(frozen=True)
class Call:
    name: str
    arguments: Any = field(default_factory=dict)   # dict, or a raw string (e.g. invalid JSON for OpenAI)
    id: str | None = None


@dataclass(frozen=True)
class ServerCall:
    """A server tool the model ran inside the response (Anthropic only): a `server_tool_use` block followed by
    its `<result_type>` block. With `ok=False` the result's content is an error object."""
    name: str = "bash_code_execution"
    result_type: str = "bash_code_execution_tool_result"
    ok: bool = True
    input: Any = field(default_factory=dict)
    content: Any = None              # default: {"type": <name>_result} or {"type": <result_type>_error, ...}
    id: str | None = None


@dataclass(frozen=True)
class Reply:
    text: str = ""
    calls: Sequence[Call] = ()
    stop_reason: str | None = None   # default: tool_use / end_turn (Anthropic), tool_calls / stop (OpenAI)
    server: Sequence[ServerCall] = ()   # Anthropic only
    container: str | None = None        # Anthropic only: the response's `container.id`


_TRUNCATED = {"max_tokens", "length"}
_REFUSED = {"refusal", "content_filter"}


class _ScriptedBackend:
    def __init__(self, script: Sequence[Reply | BaseException], name: str) -> None:
        if name != "anthropic" and any(isinstance(r, Reply) and (r.server or r.container) for r in script):
            raise ValueError("FakeLLM: server tools and containers exist only on the Anthropic backend")
        self.name = name
        self.script = list(script)
        self.requests: list[dict] = []
        self._ids = itertools.count(1)

    @property
    def anthropic(self) -> bool:
        return self.name == "anthropic"

    def _next(self, method: str, model: str, kw: dict) -> Reply:
        req = {"method": method, "model": model, "messages": copy.copy(kw.get("messages")),
               "system": kw.get("system"), "tools": kw.get("tools"), "tool_choice": kw.get("tool_choice"),
               "extra": {k: v for k, v in kw.items() if k not in ("messages", "system", "tools", "tool_choice")}}
        self.requests.append(req)
        if not self.script:
            raise AssertionError(f"FakeLLM: script exhausted at request {len(self.requests)}")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def _response(self, reply: Reply, model: str) -> tuple[Any, str]:
        ids = [c.id or f"call_{next(self._ids)}" for c in reply.calls]
        if self.anthropic:
            reason = reply.stop_reason or ("tool_use" if reply.calls else "end_turn")
            content: list[Any] = [SimpleNamespace(type="text", text=reply.text)] if reply.text else []
            for s in reply.server:
                sid = s.id or f"srvtoolu_{next(self._ids)}"
                result = s.content
                if result is None:
                    result = (SimpleNamespace(type=f"{s.name}_result") if s.ok
                              else SimpleNamespace(type=f"{s.result_type}_error", error_code="unavailable"))
                content += [SimpleNamespace(type="server_tool_use", id=sid, name=s.name, input=s.input),
                            SimpleNamespace(type=s.result_type, tool_use_id=sid, content=result)]
            content += [SimpleNamespace(type="tool_use", id=i, name=c.name, input=c.arguments)
                        for i, c in zip(ids, reply.calls, strict=True)]
            usage = {"input_tokens": 10, "output_tokens": 5}
            container = SimpleNamespace(id=reply.container, expires_at=None) if reply.container else None
            return SimpleNamespace(content=content, stop_reason=reason, model=model, usage=usage,
                                   container=container), reason
        reason = reply.stop_reason or ("tool_calls" if reply.calls else "stop")
        tool_calls = [SimpleNamespace(id=i, type="function", function=SimpleNamespace(
            name=c.name, arguments=c.arguments if isinstance(c.arguments, str) else json.dumps(c.arguments)))
            for i, c in zip(ids, reply.calls, strict=True)] or None
        message = SimpleNamespace(role="assistant", content=reply.text or None, tool_calls=tool_calls, refusal=None)
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=reason)], model=model,
                               usage=usage), reason

    @staticmethod
    def _stop(reason: str) -> str:
        return STOP_TRUNCATED if reason in _TRUNCATED else STOP_REFUSED if reason in _REFUSED else STOP_OK

    def complete(self, *, model: str, **kw: Any) -> Raw:
        reply = self._next("call", model, kw)
        response, reason = self._response(reply, model)
        return Raw(reply.text, None, self._stop(reason), reason, response.usage, model, response=response)

    def stream(self, *, model: str, **kw: Any) -> Iterator[str | Raw]:
        reply = self._next("stream", model, kw)
        response, reason = self._response(reply, model)
        yield from re.findall(r"\S+\s*|\s+", reply.text)
        yield Raw(reply.text, None, self._stop(reason), reason, response.usage, model,
                  response=response if self.anthropic else None)


class FakeLLM(LLM):
    """A naip-llm LLM whose backend plays back `script`, one item per model call."""

    def __init__(self, script: Sequence[Reply | BaseException], *, backend: str = "anthropic",
                 model: str = "fake-model", **kwargs: Any) -> None:
        super().__init__(_ScriptedBackend(script, backend), model, **kwargs)

    @property
    def requests(self) -> list[dict]:
        return self.backend.requests

    @property
    def remaining(self) -> int:
        return len(self.backend.script)
