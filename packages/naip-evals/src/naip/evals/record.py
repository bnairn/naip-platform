"""Record model calls for offline CI. No network, no API spend.

``Recording`` wraps a prompt builder. ``RecordingBackend`` is a ``naip.llm`` backend (``complete`` / ``stream``)
that returns a scripted answer and keeps the request the client handed it. ``RecordingClient`` stands in for
the provider SDK, so a check can see the payload after ``naip.llm`` has prepared it — including whether
``cache_control`` blocks survived.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Self

from naip.evals._util import get, is_number
from naip.evals.view import looks_like_request


@dataclass
class CapturedCall:
    """One recorded call: the request that went out and the response that came back.

    Field names line up with ``naip.llm.Result`` / ``Raw`` (``text``, ``model``, ``usage``, ``cost_usd``,
    ``tried``) so the same checks read a live result or a recording.
    """

    request: Any = None
    response: Any = None
    text: str | None = None
    model: str | None = None
    usage: Any = None
    cost_usd: float | None = None
    latency_ms: float | None = None
    tool_calls: list[Any] = field(default_factory=list)
    telemetry: Any = None
    tried: list[str] = field(default_factory=list)
    error: str | None = None


class Recording:
    """Append-only log of :class:`CapturedCall`. Pass it as ``EvalCase(recorder=...)``."""

    def __init__(self) -> None:
        self.calls: list[CapturedCall] = []

    def record(self, request: Any = None, response: Any = None, **fields: Any) -> CapturedCall:
        call = CapturedCall(request=request, response=response, **fields)
        if call.text is None:
            text = get(response, "text")
            if isinstance(text, str):
                call.text = text
        if not isinstance(call.model, str):
            model = get(response, "model") or get(request, "model")
            call.model = model if isinstance(model, str) else None
        if call.usage is None:
            call.usage = get(response, "usage")
        if call.cost_usd is None:
            cost = get(response, "cost_usd")
            if is_number(cost):
                call.cost_usd = float(cost)
        if not call.tried and isinstance(call.model, str):
            call.tried = [call.model]
        self.calls.append(call)
        return call

    def wrap(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Call ``fn`` and record its arguments and return value. Exceptions are recorded, then re-raised."""

        def wrapped(*args: Any, **kwargs: Any) -> Any:
            request = _call_request(args, kwargs)
            try:
                result = fn(*args, **kwargs)
            except Exception as exc:
                self.record(request, error=f"{type(exc).__name__}: {exc}")
                raise
            self.record(request, response=result)
            return result

        return wrapped


def _call_request(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    if looks_like_request(kwargs):
        return kwargs
    if len(args) == 1 and looks_like_request(args[0]):
        return args[0]
    return {"args": args, "kwargs": kwargs}


def _stop(stop_reason: str | None) -> str:
    if stop_reason in ("max_tokens", "length"):
        return "truncated"
    if stop_reason in ("refusal", "content_filter"):
        return "refused"
    return "ok"


def _usage(usage: Any, cost: float | None) -> Any:
    if usage is None:
        return SimpleNamespace(input_tokens=8, output_tokens=2, cache_read_input_tokens=0,
                               cache_creation_input_tokens=0, prompt_tokens=8, completion_tokens=2, cost=cost)
    if isinstance(usage, dict):
        data = dict(usage)
        data.setdefault("cost", cost)
        return SimpleNamespace(**data)
    return usage


def _answer(item: Any, model: str, default_text: str, default_usage: Any, default_cost: float | None) -> dict[str, Any]:
    """Normalise one script entry into text / usage / cost / stop / tools. Exceptions propagate."""
    if isinstance(item, BaseException):
        raise item
    text, usage, cost, served = default_text, default_usage, default_cost, model
    stop_reason, parsed, tools = "end_turn", None, []
    if isinstance(item, str):
        text = item
    elif isinstance(item, dict):
        if isinstance(item.get("raise"), BaseException):
            raise item["raise"]
        text = item.get("text", text)
        usage = item.get("usage", usage)
        cost = item.get("cost_usd", cost)
        served = item.get("model", served)
        stop_reason = item.get("stop_reason", stop_reason)
        parsed = item.get("parsed", parsed)
        tools = list(item.get("tool_calls") or [])
    elif item is not None:
        text = get(item, "text", text) if isinstance(get(item, "text"), str) else text
        usage = get(item, "usage", usage)
        cost = get(item, "cost_usd", cost)
        served = get(item, "model", served) or served
        stop_reason = get(item, "stop_reason", stop_reason) or stop_reason
        parsed = get(item, "parsed", parsed)
    if tools and stop_reason == "end_turn":
        stop_reason = "tool_use"
    return {"text": text or "", "usage": usage, "cost_usd": cost, "model": served, "stop_reason": stop_reason,
            "parsed": parsed, "tool_calls": tools}


def _content_blocks(answer: dict[str, Any]) -> list[Any]:
    text, tools = answer["text"], answer["tool_calls"]
    content: list[Any] = []
    if text and not tools:
        content.append(SimpleNamespace(type="text", text=text))
    for index, tool in enumerate(tools):
        arguments = tool.get("arguments", tool.get("input", {}))
        content.append(SimpleNamespace(type="tool_use", id=tool.get("id", f"t{index + 1}"),
                                       name=tool.get("name", ""), input=arguments))
    return content


def _json_or_none(text: str) -> Any:
    if not text.startswith("{"):
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _raw(answer: dict[str, Any]) -> Any:
    text = answer["text"]
    response = _provider_response(answer, _content_blocks(answer))
    try:
        from naip.llm.backends import Raw
    except ImportError:
        return SimpleNamespace(text=text, parsed=answer["parsed"], stop=_stop(answer["stop_reason"]),
                               stop_reason=answer["stop_reason"], usage=answer["usage"], model=answer["model"],
                               cost_usd=answer["cost_usd"], response=response)
    return Raw(text, answer["parsed"], _stop(answer["stop_reason"]), answer["stop_reason"], answer["usage"],
               answer["model"], cost_usd=answer["cost_usd"], response=response)


def _provider_response(answer: dict[str, Any], content: list[Any]) -> Any:
    usage = _usage(answer["usage"], answer["cost_usd"])
    tool_calls = []
    for index, tool in enumerate(answer["tool_calls"]):
        arguments = tool.get("arguments", tool.get("input", {}))
        tool_calls.append(SimpleNamespace(
            id=tool.get("id", f"t{index + 1}"),
            function=SimpleNamespace(name=tool.get("name", ""), arguments=json.dumps(arguments)),
        ))
    message = SimpleNamespace(content=answer["text"] if not tool_calls else None, refusal=None,
                              tool_calls=tool_calls or None)
    finish = "tool_calls" if tool_calls else ("length" if answer["stop_reason"] in ("max_tokens", "length") else "stop")
    if answer["stop_reason"] in ("refusal", "content_filter"):
        finish = "content_filter"
    stop_reason = "tool_use" if tool_calls else answer["stop_reason"]
    blocks = content or [SimpleNamespace(type="text", text=answer["text"])]
    return SimpleNamespace(model=answer["model"], content=blocks, stop_reason=stop_reason,
                           choices=[SimpleNamespace(message=message, finish_reason=finish)],
                           usage=usage, parsed_output=answer["parsed"])


class _Script:
    def __init__(self, script: Sequence[Any] | None, text: str, usage: Any, cost_usd: float | None) -> None:
        self.script = list(script or [])
        self.text, self.usage, self.cost_usd = text, usage, cost_usd

    def pop(self, model: str) -> dict[str, Any]:
        item = self.script.pop(0) if self.script else None
        answer = _answer(item, model, self.text, self.usage, self.cost_usd)
        if answer["usage"] is None:
            answer["usage"] = _usage(None, answer["cost_usd"])
        return answer


class RecordingBackend:
    """``naip.llm`` backend that records ``complete`` / ``stream`` requests and returns a scripted answer.

        llm = LLM(RecordingBackend(text="ok"), "claude-haiku-4-5")
    """

    name = "recording"

    def __init__(self, script: Sequence[Any] | None = None, *, text: str = "ok", usage: Any = None,
                 cost_usd: float | None = 0.0, recorder: Recording | None = None) -> None:
        self.recording = recorder or Recording()
        self._script = _Script(script, text, usage, cost_usd)

    @property
    def calls(self) -> list[CapturedCall]:
        return self.recording.calls

    def complete(self, *, model: str, system: Any = None, messages: list | None = None, max_tokens: int | None = None,
                 output: Any = None, effort: str | None = None, **extra: Any) -> Any:
        return self._once(model=model, system=system, messages=messages, max_tokens=max_tokens, output=output,
                          effort=effort, **extra)

    def stream(self, *, model: str, system: Any = None, messages: list | None = None, max_tokens: int | None = None,
               effort: str | None = None, **extra: Any) -> Iterator[Any]:
        raw = self._once(model=model, system=system, messages=messages, max_tokens=max_tokens, output=None,
                         effort=effort, **extra)
        if getattr(raw, "text", ""):
            yield raw.text
        yield raw

    def _once(self, **request: Any) -> Any:
        model = request.get("model") or ""
        try:
            answer = self._script.pop(model)
        except Exception as exc:
            self.recording.record(request, error=f"{type(exc).__name__}: {exc}",
                                  model=model if isinstance(model, str) else None)
            raise
        raw = _raw(answer)
        self.recording.record(request, response=raw, text=raw.text, model=raw.model, usage=raw.usage,
                              cost_usd=raw.cost_usd, tool_calls=list(answer["tool_calls"]), tried=[raw.model])
        return raw


class _SDKMethod:
    def __init__(self, client: RecordingClient, kind: str) -> None:
        self.client, self.kind = client, kind

    def create(self, **kwargs: Any) -> Any:
        return self.client._respond(self.kind, "create", kwargs)

    def parse(self, **kwargs: Any) -> Any:
        return self.client._respond(self.kind, "parse", kwargs)

    def stream(self, **kwargs: Any) -> Any:
        return self.client._respond(self.kind, "stream", kwargs)


class _AnthropicStream:
    """The context manager ``AnthropicBackend.stream`` expects."""

    def __init__(self, text: str, final: Any) -> None:
        self.text_stream = iter([text] if text else [])
        self._final = final

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def get_final_message(self) -> Any:
        return self._final


class RecordingClient:
    """Fake Anthropic or OpenAI SDK client. Records every ``create`` / ``parse`` / ``stream``.

    Anthropic: ``client.messages`` and ``client.beta.messages``. OpenAI: ``client.chat.completions``.
    Pair it with ``OpenAIBackend`` or ``AnthropicBackend`` to assert on the payload that would have
    left the process, still with zero API spend.
    """

    def __init__(self, script: Sequence[Any] | None = None, *, text: str = "ok", usage: Any = None,
                 cost_usd: float | None = 0.0, recorder: Recording | None = None) -> None:
        self.recording = recorder or Recording()
        self._script = _Script(script, text, usage, cost_usd)
        self.messages = _SDKMethod(self, "messages")
        self.beta = SimpleNamespace(messages=_SDKMethod(self, "beta.messages"))
        self.chat = SimpleNamespace(completions=_SDKMethod(self, "chat.completions"))

    @property
    def calls(self) -> list[CapturedCall]:
        return self.recording.calls

    def _respond(self, kind: str, method: str, kwargs: dict[str, Any]) -> Any:
        model = kwargs.get("model") or ""
        try:
            answer = self._script.pop(model if isinstance(model, str) else "")
        except Exception as exc:
            self.recording.record(kwargs, error=f"{type(exc).__name__}: {exc}")
            raise
        if method == "parse" and answer["parsed"] is None and isinstance(answer["text"], str):
            answer["parsed"] = _json_or_none(answer["text"])
        response = _provider_response(answer, _content_blocks(answer))
        tried = [answer["model"]] if isinstance(answer["model"], str) else []
        self.recording.record(kwargs, response=response, text=answer["text"], model=answer["model"],
                              usage=response.usage, cost_usd=answer["cost_usd"], tool_calls=list(answer["tool_calls"]),
                              tried=tried)
        streaming = method == "stream" or (method == "create" and kwargs.get("stream"))
        if streaming and kind.startswith("chat"):
            return iter(_openai_chunks(answer["text"], answer["model"], response.usage))
        if streaming:
            return _AnthropicStream(answer["text"], response)
        return response


def _openai_chunks(text: str, model: str, usage: Any) -> list[Any]:
    delta = SimpleNamespace(content=text, refusal=None)
    choice = SimpleNamespace(delta=delta, finish_reason="stop")
    return [
        SimpleNamespace(model=model, usage=None, choices=[choice]),
        SimpleNamespace(model=model, usage=usage, choices=[]),
    ]
