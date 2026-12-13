"""Normalise a target return value into a ``CallView``.

Accepts a ``naip.llm.Result`` / ``Raw``, a ``naip.cost.Usage``, an Anthropic or OpenAI usage object, a dict,
or a plain string. ``naip.cost.normalize_usage`` is used when that package is installed, so token counts
match the ledger; a small local reader covers the same fields when it is not.
"""

from __future__ import annotations

import json
from typing import Any

from naip.evals._util import get, is_number, jsonable
from naip.evals.model import CallView, ToolCall

_USAGE_FIELDS = ("input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "cache_read_tokens",
                 "cache_read_input_tokens", "cache_creation_input_tokens")


def _load_normalize() -> Any:
    try:
        from naip.cost import normalize_usage
    except ImportError:
        return None
    return normalize_usage


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _normalize_local(usage: Any) -> tuple[int, int, int, int]:
    """input, output, cache_read, cache_write. Same fields as ``naip.cost.normalize_usage``."""
    if usage is None:
        return 0, 0, 0, 0
    inp = _int(get(usage, "input_tokens"))
    out = _int(get(usage, "output_tokens"))
    read = _int(get(usage, "cache_read_input_tokens")) or _int(get(usage, "cache_read_tokens"))
    creation = get(usage, "cache_creation")
    if creation is not None and (get(creation, "ephemeral_5m_input_tokens") is not None
                                 or get(creation, "ephemeral_1h_input_tokens") is not None):
        write = _int(get(creation, "ephemeral_5m_input_tokens")) + _int(get(creation, "ephemeral_1h_input_tokens"))
    else:
        write = _int(get(usage, "cache_creation_input_tokens")) + _int(get(usage, "cache_write_tokens"))
    if not inp and not out:
        prompt = _int(get(usage, "prompt_tokens"))
        out = _int(get(usage, "completion_tokens"))
        details = get(usage, "prompt_tokens_details")
        cached = _int(get(details, "cached_tokens")) if details is not None else 0
        inp, read = max(prompt - cached, 0), read or cached
    return inp, out, read, write


def token_counts(usage: Any) -> tuple[int, int, int, int] | None:
    """``(input, output, cache_read, cache_write)`` or ``None`` when there is no usage."""
    if usage is None:
        return None
    normalize = _load_normalize()
    if normalize is not None:
        u = normalize(usage)
        return (u.input_tokens, u.output_tokens, u.cache_read_tokens,
                u.cache_write_5m_tokens + u.cache_write_1h_tokens)
    return _normalize_local(usage)


def _layers(output: Any, captured: Any) -> list[Any]:
    found: list[Any] = []

    def add(obj: Any) -> None:
        if obj is None or any(obj is existing for existing in found):
            return
        found.append(obj)

    add(output)
    if isinstance(output, dict):
        for key in ("result", "response", "output"):
            inner = output.get(key)
            if not isinstance(inner, (str, int, float, bool)):
                add(inner)
    if captured is not None:
        add(captured)
        add(get(captured, "response"))
        add(get(captured, "request"))
    snapshot = tuple(found)
    for obj in snapshot:
        inner = get(obj, "response")
        if not isinstance(inner, (str, int, float, bool)):
            add(inner)
    return found


def _text_of(layer: Any) -> str | None:
    if isinstance(layer, str):
        return layer
    text = get(layer, "text")
    if isinstance(text, str):
        return text
    content = get(layer, "content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            else:
                block_text = get(block, "text")
                if isinstance(block_text, str):
                    parts.append(block_text)
        if parts:
            return "".join(parts)
    choices = get(layer, "choices")
    if choices:
        message = get(choices[0], "message")
        message_content = get(message, "content")
        if isinstance(message_content, str):
            return message_content
    output = get(layer, "output")
    if isinstance(output, str):
        return output
    return None


def _add_model(models: list[str], value: Any) -> None:
    if isinstance(value, str):
        if value and value not in models:
            models.append(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _add_model(models, item)


def _models(layers: list[Any], metadata: dict[str, Any]) -> tuple[str | None, tuple[str, ...]]:
    models: list[str] = []
    for layer in layers:
        _add_model(models, get(layer, "model"))
    served = models[0] if models else None
    for layer in layers:
        for key in ("tried", "models", "fallback_models", "fallbacks"):
            _add_model(models, get(layer, key))
    for key in ("model", "tried", "models", "fallback_models", "fallbacks"):
        _add_model(models, metadata.get(key))
    if served is None and models:
        served = models[0]
    return served, tuple(models)


def _usage_of(layers: list[Any]) -> Any:
    for layer in layers:
        usage = get(layer, "usage")
        if usage is not None:
            return usage
        if any(get(layer, name) is not None for name in _USAGE_FIELDS):
            return layer
    return None


def _provider_cost(usage: Any) -> float | None:
    if usage is None:
        return None
    cost = get(usage, "cost")
    if is_number(cost):
        return float(cost)
    extra = get(usage, "model_extra")
    if isinstance(extra, dict) and is_number(extra.get("cost")):
        return float(extra["cost"])
    return None


def _cost(layers: list[Any], model: str | None, usage: Any) -> float | None:
    for layer in layers:
        cost = get(layer, "cost_usd")
        if is_number(cost):
            return float(cost)
    reported = _provider_cost(usage)
    if reported is not None:
        return reported
    if not model or usage is None:
        return None
    try:
        from naip.cost import compute_cost, price_for
    except ImportError:
        return None
    if price_for(model) is None:
        return None
    return float(compute_cost(model, usage))


def _args(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {"_raw": value}
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    if value is None:
        return {}
    return {"value": jsonable(value)}


def _absorb(item: Any, add: Any) -> None:
    if item is None or isinstance(item, str):
        return
    kind = get(item, "type")
    fn = get(item, "function")
    if kind == "tool_use" or (fn is None and get(item, "name") and get(item, "input") is not None
                              and kind in (None, "tool_use")):
        add(get(item, "name"), _args(get(item, "input")), get(item, "id"))
        return
    if fn is not None and get(fn, "name"):
        add(get(fn, "name"), _args(get(fn, "arguments")), get(item, "id"))
        return
    if get(item, "name") and get(item, "arguments") is not None and kind not in ("text", "image", "image_url"):
        add(get(item, "name"), _args(get(item, "arguments")), get(item, "id"))


def _tool_calls(layers: list[Any], captured: Any) -> tuple[ToolCall, ...]:
    calls: list[ToolCall] = []
    seen: set[tuple[Any, ...]] = set()

    def add(name: Any, arguments: dict[str, Any], id_: Any) -> None:
        if not isinstance(name, str) or not name:
            return
        key = (name, json.dumps(arguments, sort_keys=True, default=str), id_)
        if key in seen:
            return
        seen.add(key)
        calls.append(ToolCall(name, arguments, id_ if isinstance(id_, str) else None))

    explicit = get(captured, "tool_calls") if captured is not None else None
    if explicit:
        for item in explicit:
            _absorb(item, add)
        return tuple(calls)

    sources: list[Any] = []
    for layer in layers:
        layer_calls = get(layer, "tool_calls")
        if layer_calls:
            sources.append(layer_calls)
        content = get(layer, "content")
        if isinstance(content, list):
            sources.append(content)
        choices = get(layer, "choices")
        if choices:
            message = get(choices[0], "message")
            message_calls = get(message, "tool_calls")
            if message_calls:
                sources.append(message_calls)
            message_content = get(message, "content")
            if isinstance(message_content, list):
                sources.append(message_content)
    for source in sources:
        for item in source:
            _absorb(item, add)
    return tuple(calls)


def looks_like_request(obj: Any) -> bool:
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return False
    if isinstance(obj, (list, tuple)):
        return any(get(item, "content") is not None or get(item, "cache_control") is not None
                   or get(item, "type") is not None for item in obj)
    if get(obj, "messages") is not None or get(obj, "system") is not None:
        return True
    content = get(obj, "content")
    return content is not None and (get(obj, "role") is not None or get(obj, "cache_control") is not None
                                    or isinstance(content, list))


def resolve_request(output: Any, captured: Any) -> Any:
    """The outgoing payload: the recorded SDK call, or the output when that itself is the request."""
    request = get(captured, "request") if captured is not None else None
    if isinstance(request, dict) and "kwargs" in request and looks_like_request(request.get("kwargs")):
        return request["kwargs"]
    if looks_like_request(request):
        return request
    for layer in _layers(output, captured):
        if layer is captured:
            continue
        if looks_like_request(layer):
            return layer
        nested = get(layer, "request")
        if looks_like_request(nested):
            return nested
    return None


def _telemetry(output: Any, captured: Any, metadata: dict[str, Any]) -> str:
    blobs: list[str] = []
    for obj in (get(captured, "telemetry") if captured is not None else None,
                get(output, "telemetry"), metadata.get("telemetry")):
        if obj is None:
            continue
        blobs.append(obj if isinstance(obj, str) else json.dumps(jsonable(obj), sort_keys=True))
    return "\n".join(blobs)


def _latency(measured_ms: float, output: Any, captured: Any) -> float:
    for obj in (captured, output):
        value = get(obj, "latency_ms")
        if is_number(value):
            return float(value)
    return measured_ms


def _parsed(layers: list[Any]) -> Any:
    for layer in layers:
        parsed = get(layer, "parsed")
        if parsed is not None:
            return parsed
    return None


def build_view(output: Any, captured: Any, measured_ms: float, metadata: dict[str, Any] | None = None) -> CallView:
    meta = metadata or {}
    layers = _layers(output, captured)
    text = ""
    for layer in layers:
        found = _text_of(layer)
        if found is not None:
            text = found
            break
    model, models = _models(layers, meta)
    usage = _usage_of(layers)
    counts = token_counts(usage) if usage is not None else None
    inp = out = read = write = 0
    if counts is not None:
        inp, out, read, write = counts
    return CallView(
        text=text, model=model, models=models, usage_present=usage is not None,
        input_tokens=inp, output_tokens=out, cache_read_tokens=read, cache_write_tokens=write,
        cost_usd=_cost(layers, model, usage), latency_ms=_latency(measured_ms, output, captured),
        request=resolve_request(output, captured), tool_calls=_tool_calls(layers, captured),
        telemetry_text=_telemetry(output, captured, meta), parsed=_parsed(layers),
    )
