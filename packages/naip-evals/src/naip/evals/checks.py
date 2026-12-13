"""Built-in assertions for the regressions NAIP apps actually hit.

Cache checks read the outgoing request (a prompt builder's return value, or the SDK kwargs a
``RecordingClient`` captured). They fail when a ``cache_control`` block has been flattened into a
string, which is the companion#133 regression. Cost, latency and token checks read ``naip.llm``
results and plain dicts. Nothing in this module calls a model.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from naip.evals._util import excerpt, get, usd
from naip.evals.model import CallView, CheckResult, Observation

_PASS_WORDS = {"pass", "passed", "yes", "true", "ok"}


def verdict(value: Any, name: str) -> CheckResult:
    """Interpret a check or judge return value. Strings that do not start with ``pass`` are failures."""
    if isinstance(value, CheckResult):
        return value if value.name else CheckResult(name, value.passed, value.message, value.details)
    if isinstance(value, bool):
        return CheckResult(name, value, "pass" if value else "fail")
    if isinstance(value, str):
        text = value.strip()
        if text.startswith(("{", "[")):
            try:
                return verdict(json.loads(text), name)
            except json.JSONDecodeError:
                pass
        lowered = text.lower()
        if lowered in _PASS_WORDS or lowered.startswith("pass"):
            return CheckResult(name, True, text or "pass")
        return CheckResult(name, False, text or "fail")
    if isinstance(value, dict):
        flag = next((value[key] for key in ("pass", "passed", "ok") if key in value), None)
        if not isinstance(flag, bool):
            return CheckResult(name, False, "judge verdict has no boolean pass field")
        reason = value.get("reason") or value.get("message") or ("pass" if flag else "fail")
        return CheckResult(name, flag, str(reason))
    for attr in ("passed", "ok"):
        flag = getattr(value, attr, None)
        if isinstance(flag, bool):
            reason = getattr(value, "reason", None) or getattr(value, "message", None) or ("pass" if flag else "fail")
            return CheckResult(name, flag, str(reason))
    flag = getattr(value, "pass", None)  # ``pass`` is a keyword; the attribute is still a legal name
    if isinstance(flag, bool):
        reason = getattr(value, "reason", None) or getattr(value, "message", None) or ("pass" if flag else "fail")
        return CheckResult(name, flag, str(reason))
    parsed = getattr(value, "parsed", None)
    if parsed is not None:
        return verdict(parsed, name)
    text = getattr(value, "text", None)
    if isinstance(text, str):
        return verdict(text, name)
    return CheckResult(name, False, f"unrecognised verdict ({type(value).__name__})")


def _cc_dict(cc: Any) -> dict[str, Any] | None:
    if cc is None:
        return None
    if isinstance(cc, str):
        return {"type": cc}
    if isinstance(cc, dict):
        return {k: v for k, v in cc.items() if v is not None}
    dump = getattr(cc, "model_dump", None)
    if callable(dump):
        try:
            data = dump()
        except Exception:  # noqa: BLE001
            data = None
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
    kind = getattr(cc, "type", None)
    if kind is None:
        return None
    data = {"type": kind}
    ttl = getattr(cc, "ttl", None)
    if ttl:
        data["ttl"] = ttl
    return data


def _is_message(obj: Any) -> bool:
    return not isinstance(obj, str) and get(obj, "role") is not None and get(obj, "content") is not None


def iter_blocks(payload: Any):
    """Yield ``(role, block)`` for every structured content block on a request.

    ``role`` is ``"system"`` for a system prompt, otherwise the message role. Plain strings yield
    nothing: that is the flattened shape cache checks reject.
    """
    if payload is None or isinstance(payload, (str, int, float, bool)):
        return
    if type(payload).__name__ == "CapturedCall":
        yield from iter_blocks(get(payload, "request"))
        return
    if isinstance(payload, (list, tuple)):
        for item in payload:
            if _is_message(item):
                yield from _walk_message(item)
            elif not isinstance(item, str):
                yield None, item
        return
    system = get(payload, "system")
    messages = get(payload, "messages")
    if system is None and messages is None:
        nested = get(payload, "request")
        if nested is not None and nested is not payload:
            yield from iter_blocks(nested)
            return
        content = get(payload, "content")
        if content is not None or get(payload, "cache_control") is not None:
            if get(payload, "cache_control") is not None:
                yield get(payload, "role"), payload
            yield from _walk_content(get(payload, "role"), content)
        return
    if system is not None:
        if isinstance(system, list):
            for block in system:
                if _is_message(block):
                    yield from _walk_message(block)
                elif not isinstance(block, str):
                    yield "system", block
        elif not isinstance(system, str):
            yield "system", system
    if messages:
        for message in messages:
            yield from _walk_message(message)


def _walk_message(message: Any):
    if isinstance(message, str) or message is None:
        return
    role = get(message, "role")
    if get(message, "cache_control") is not None:
        yield role, message
    yield from _walk_content(role, get(message, "content"))


def _walk_content(role: Any, content: Any):
    if isinstance(content, list):
        for block in content:
            if _is_message(block):
                yield from _walk_message(block)
            elif not isinstance(block, str):
                yield role, block
    elif content is not None and not isinstance(content, str):
        yield role, content


def _markers(payload: Any) -> list[tuple[Any, str | None, dict[str, Any]]]:
    found = []
    for role, block in iter_blocks(payload):
        cc = _cc_dict(get(block, "cache_control"))
        if not cc:
            continue
        text = get(block, "text")
        if not isinstance(text, str):
            content = get(block, "content")
            text = content if isinstance(content, str) else None
        found.append((role, text, cc))
    return found


def _has_string_content(payload: Any) -> bool:
    if isinstance(payload, str):
        return True
    system = get(payload, "system")
    if isinstance(system, str):
        return True
    messages = get(payload, "messages") or []
    return any(isinstance(get(message, "content"), str) for message in messages)


def _same_marker(source: tuple[Any, str | None, dict[str, Any]],
                 sent: tuple[Any, str | None, dict[str, Any]]) -> bool:
    role, text, cc = source
    sent_role, sent_text, sent_cc = sent
    if cc != sent_cc:
        return False
    if role and sent_role and role != sent_role:
        return False
    if not text:
        return True
    if not sent_text:
        return False
    return text in sent_text or sent_text in text


def _missing_markers(source: list, sent: list) -> list:
    remaining = list(sent)
    missing = []
    for marker in source:
        for index, candidate in enumerate(remaining):
            if _same_marker(marker, candidate):
                del remaining[index]
                break
        else:
            missing.append(marker)
    return missing


class HasCacheControl:
    """The outgoing request still has structured blocks carrying ``cache_control``.

    Fails when the content was flattened to a string (companion#133: ``OpenAIBackend._flatten`` used to
    drop the marker before OpenRouter saw it). ``cache_type`` matches ``cache_control["type"]``
    (usually ``"ephemeral"``). ``role`` limits the count to ``"system"`` or a message role.
    """

    def __init__(self, *, cache_type: str | None = None, role: str | None = None, min_blocks: int = 1,
                 name: str | None = None) -> None:
        if min_blocks < 1:
            raise ValueError("min_blocks must be >= 1")
        self.cache_type, self.role, self.min_blocks = cache_type, role, min_blocks
        self.name = name or "has_cache_control"

    def run(self, obs: Observation) -> CheckResult:
        request = obs.view.request
        if request is None:
            return CheckResult(self.name, False,
                               "no outgoing request to inspect (return the request, or record the SDK call)")
        found = [(role, block) for role, block in iter_blocks(request) if _block_matches(role, block, self)]
        if len(found) >= self.min_blocks:
            noun = "block" if len(found) == 1 else "blocks"
            return CheckResult(self.name, True, f"{len(found)} cache_control {noun} on the outgoing request",
                               {"blocks": len(found)})
        hint = ""
        if _has_string_content(request):
            hint = "; content is a plain string, so a cache_control marker cannot survive"
        where = f" role={self.role!r}" if self.role else ""
        kind = f" type={self.cache_type!r}" if self.cache_type else ""
        return CheckResult(self.name, False,
                           f"{len(found)} cache_control blocks on the outgoing request, need {self.min_blocks}"
                           f"{where}{kind}{hint}",
                           {"blocks": len(found)})


def _block_matches(role: Any, block: Any, check: HasCacheControl) -> bool:
    cc = _cc_dict(get(block, "cache_control"))
    if not cc:
        return False
    if check.role and role != check.role:
        return False
    return not check.cache_type or cc.get("type") == check.cache_type


class CacheControlPreserved:
    """Every ``cache_control`` block on the case input is still on the outgoing request.

    The input is the prompt the app built. The outgoing request is what a recorder captured, or the
    target's return value when that is the payload. A flattened string fails the check.
    """

    def __init__(self, *, name: str | None = None) -> None:
        self.name = name or "cache_control_preserved"

    def run(self, obs: Observation) -> CheckResult:
        source = _markers(obs.case.input)
        if not source:
            return CheckResult(self.name, False, "input has no cache_control blocks to preserve")
        sent_payload = obs.view.request
        if sent_payload is None:
            return CheckResult(self.name, False, "no outgoing request to compare against the built prompt")
        missing = _missing_markers(source, _markers(sent_payload))
        if not missing:
            noun = "block" if len(source) == 1 else "blocks"
            return CheckResult(self.name, True, f"{len(source)} cache_control {noun} preserved",
                               {"blocks": len(source)})
        role, text, cc = missing[0]
        where = f"role={role} " if role else ""
        hint = ""
        if _has_string_content(sent_payload):
            hint = "; outgoing content is a plain string"
        shown = text if text is None or len(text) <= 40 else text[:37] + "..."
        return CheckResult(
            self.name, False,
            f"cache_control dropped before send ({len(missing)} of {len(source)}); {where}type={cc.get('type')!r} "
            f"text={shown!r}{hint}",
            {"missing": len(missing), "source": len(source)},
        )


class HasCacheHit:
    """Cached prompt tokens were read (``cache_read_tokens`` / Anthropic ``cache_read_input_tokens`` > 0).

    A cache write is not a hit. Missing usage fails the check rather than counting as zero.
    """

    def __init__(self, *, name: str | None = None) -> None:
        self.name = name or "has_cache_hit"

    def run(self, obs: Observation) -> CheckResult:
        view = obs.view
        if not view.usage_present:
            return CheckResult(self.name, False, "no usage on the result")
        if view.cache_read_tokens <= 0:
            return CheckResult(self.name, False, "cache read tokens are 0")
        return CheckResult(self.name, True, f"cache read tokens {view.cache_read_tokens}",
                           {"cache_read_tokens": view.cache_read_tokens})


class ModelAllowed:
    """The served model, and by default the fallback list, stay inside ``allowed``.

    Models are read from ``model``, ``tried``, ``fallback_models`` / ``fallbacks`` on the result, the
    recorded request, and ``case.metadata``. Intimate-mode isolation keeps a disallowed model out of
    the fallback list even when this turn did not call it. ``include_fallbacks=False`` checks only the
    model that actually answered.
    """

    def __init__(self, allowed: Sequence[str], *, include_fallbacks: bool = True, name: str | None = None) -> None:
        self.allowed = tuple(allowed)
        self.include_fallbacks = include_fallbacks
        self.name = name or "model_allowed"

    def run(self, obs: Observation) -> CheckResult:
        models = _models_under_test(obs.view, self.include_fallbacks)
        if not models:
            return CheckResult(self.name, False, "no model on the result")
        allowed = set(self.allowed)
        blocked = [model for model in models if model not in allowed]
        if blocked:
            return CheckResult(self.name, False,
                               f"model {blocked[0]!r} is not allowed (allowed: {', '.join(self.allowed) or 'none'})",
                               {"models": list(models), "blocked": blocked})
        return CheckResult(self.name, True, f"models within the allowed set: {', '.join(models)}",
                           {"models": list(models)})


class ModelForbidden:
    """Neither the served model nor (by default) the fallback list uses a forbidden model."""

    def __init__(self, forbidden: Sequence[str], *, include_fallbacks: bool = True,
                 name: str | None = None) -> None:
        self.forbidden = tuple(forbidden)
        self.include_fallbacks = include_fallbacks
        self.name = name or "model_forbidden"

    def run(self, obs: Observation) -> CheckResult:
        models = _models_under_test(obs.view, self.include_fallbacks)
        if not models:
            return CheckResult(self.name, False, "no model on the result")
        banned = set(self.forbidden)
        hit = [model for model in models if model in banned]
        if hit:
            return CheckResult(self.name, False, f"forbidden model {hit[0]!r} is in the chain",
                               {"models": list(models), "forbidden": hit})
        return CheckResult(self.name, True, f"chain avoids forbidden models: {', '.join(models)}",
                           {"models": list(models)})


def _models_under_test(view: CallView, include_fallbacks: bool) -> list[str]:
    if include_fallbacks:
        return list(view.models)
    return [view.model] if view.model else []


class NoPayloadLeakage:
    """Forbidden substrings (PII, a system prompt, a secret) must not appear in output or telemetry.

    The outgoing request and the case input are not scanned: that is where the secret is supposed to
    be. ``case_sensitive`` defaults to true.
    """

    def __init__(self, forbidden: Sequence[str], *, case_sensitive: bool = True, name: str | None = None) -> None:
        self.forbidden = tuple(forbidden)
        if not self.forbidden or any(not isinstance(item, str) or item == "" for item in self.forbidden):
            raise ValueError("NoPayloadLeakage needs at least one non-empty forbidden string")
        self.case_sensitive = case_sensitive
        self.name = name or "no_payload_leakage"

    def run(self, obs: Observation) -> CheckResult:
        surfaces = {"output": _output_blob(obs.view), "telemetry": obs.view.telemetry_text}
        hits: list[str] = []
        for needle in self.forbidden:
            where = [name for name, blob in surfaces.items() if needle_in(needle, blob, self.case_sensitive)]
            if where:
                shown = needle if len(needle) <= 40 else needle[:37] + "..."
                hits.append(f"{shown!r} in {' and '.join(where)}")
        if hits:
            return CheckResult(self.name, False, "leaked " + "; ".join(hits), {"hits": len(hits)})
        return CheckResult(self.name, True, f"{len(self.forbidden)} forbidden strings absent from output and telemetry")


def needle_in(needle: str, blob: str, case_sensitive: bool) -> bool:
    if not blob:
        return False
    if case_sensitive:
        return needle in blob
    return needle.lower() in blob.lower()


def _parsed_text(parsed: Any) -> str:
    if isinstance(parsed, (dict, list, str, int, float, bool)):
        return json.dumps(parsed, default=str)
    dump = getattr(parsed, "model_dump", None)
    if callable(dump):
        try:
            return json.dumps(dump(), default=str)
        except Exception:  # noqa: BLE001 - leakage scan must still see a string
            return str(parsed)
    return str(parsed)


def _output_blob(view: CallView) -> str:
    parts = [view.text]
    if view.parsed is not None:
        parts.append(_parsed_text(view.parsed))
    for call in view.tool_calls:
        parts.append(call.name)
        parts.append(json.dumps(call.arguments, default=str))
    return "\n".join(parts)


class MaxCostUsd:
    """``cost_usd`` is present and ``<= limit``. A missing cost fails.

    An explicit ``cost_usd`` (including ``0``) is used as-is. Otherwise a provider ``usage.cost`` is
    used, and if ``naip-cost`` is installed and the model has a price, the cost is computed from usage.
    """

    def __init__(self, limit: float, *, name: str | None = None) -> None:
        self.limit = float(limit)
        self.name = name or "max_cost_usd"

    def run(self, obs: Observation) -> CheckResult:
        cost = obs.view.cost_usd
        if cost is None:
            return CheckResult(self.name, False, "no cost on the result")
        if cost > self.limit:
            return CheckResult(self.name, False, f"cost {usd(cost)} exceeds {usd(self.limit)}",
                               {"cost_usd": cost, "limit": self.limit})
        return CheckResult(self.name, True, f"cost {usd(cost)} within {usd(self.limit)}",
                           {"cost_usd": cost, "limit": self.limit})


class MaxTokens:
    """Token total is present and ``<= limit``.

    ``kind`` is ``total`` (default: input + output + cache read + cache write), ``input`` (prompt side,
    cache included) or ``output``. Missing usage fails.
    """

    def __init__(self, limit: int, *, kind: str = "total", name: str | None = None) -> None:
        if kind not in ("total", "input", "output"):
            raise ValueError("kind must be 'total', 'input' or 'output'")
        self.limit, self.kind = int(limit), kind
        self.name = name or "max_tokens"

    def run(self, obs: Observation) -> CheckResult:
        view = obs.view
        if not view.usage_present:
            return CheckResult(self.name, False, "no usage on the result")
        count = {"total": view.tokens.total, "input": view.tokens.prompt, "output": view.output_tokens}[self.kind]
        if count > self.limit:
            return CheckResult(self.name, False, f"{self.kind} tokens {count} exceeds {self.limit}",
                               {"tokens": count, "limit": self.limit, "kind": self.kind})
        return CheckResult(self.name, True, f"{self.kind} tokens {count} within {self.limit}",
                           {"tokens": count, "limit": self.limit, "kind": self.kind})


class MaxLatencyMs:
    """Latency is ``<= limit``. A recorded ``latency_ms`` wins over the runner's clock; otherwise the clock is used."""

    def __init__(self, limit: float, *, name: str | None = None) -> None:
        self.limit = float(limit)
        self.name = name or "max_latency_ms"

    def run(self, obs: Observation) -> CheckResult:
        latency = obs.view.latency_ms
        if latency > self.limit:
            return CheckResult(self.name, False, f"latency {latency:.1f} ms exceeds {self.limit:.1f} ms",
                               {"latency_ms": latency, "limit": self.limit})
        return CheckResult(self.name, True, f"latency {latency:.1f} ms within {self.limit:.1f} ms",
                           {"latency_ms": latency, "limit": self.limit})


class Contains:
    """The output text contains ``text``. ``case_sensitive`` defaults to true."""

    def __init__(self, text: str, *, case_sensitive: bool = True, name: str | None = None) -> None:
        if not isinstance(text, str) or text == "":
            raise ValueError("Contains needs a non-empty string")
        self.text, self.case_sensitive = text, case_sensitive
        self.name = name or "contains"

    def run(self, obs: Observation) -> CheckResult:
        if needle_in(self.text, obs.view.text, self.case_sensitive):
            return CheckResult(self.name, True, f"output contains {self.text!r}")
        if not obs.view.text:
            return CheckResult(self.name, False, f"output is empty; expected {self.text!r}")
        return CheckResult(self.name, False,
                           f"output does not contain {self.text!r} (output: {excerpt(obs.view.text)!r})")


class NotContains:
    """The output text does not contain ``text``."""

    def __init__(self, text: str, *, case_sensitive: bool = True, name: str | None = None) -> None:
        if not isinstance(text, str) or text == "":
            raise ValueError("NotContains needs a non-empty string")
        self.text, self.case_sensitive = text, case_sensitive
        self.name = name or "not_contains"

    def run(self, obs: Observation) -> CheckResult:
        if needle_in(self.text, obs.view.text, self.case_sensitive):
            return CheckResult(self.name, False, f"output contains {self.text!r}")
        return CheckResult(self.name, True, f"output does not contain {self.text!r}")


class MatchesRegex:
    """``re.search`` of ``pattern`` against the output text. Anchor the pattern for a full match."""

    def __init__(self, pattern: str, *, flags: int = 0, name: str | None = None) -> None:
        try:
            self._re = re.compile(pattern, flags)
        except re.error as exc:
            raise ValueError(f"invalid pattern: {exc}") from exc
        self.pattern = pattern
        self.name = name or "matches_regex"

    def run(self, obs: Observation) -> CheckResult:
        if self._re.search(obs.view.text):
            return CheckResult(self.name, True, f"output matches /{self.pattern}/")
        if not obs.view.text:
            return CheckResult(self.name, False, f"output is empty; expected /{self.pattern}/")
        return CheckResult(self.name, False,
                           f"output does not match /{self.pattern}/ (output: {excerpt(obs.view.text)!r})")


class ValidJson:
    """The output is a JSON object. ``naip.llm`` ``Result.parsed`` (or any ``model_dump()`` object) counts.

    ``required_keys`` must be present on that object. A JSON array is valid JSON and still fails when keys
    are required, and fails without them too: the check expects an object.
    """

    def __init__(self, required_keys: Sequence[str] = (), *, name: str | None = None) -> None:
        self.required_keys = tuple(required_keys)
        self.name = name or "valid_json"

    def run(self, obs: Observation) -> CheckResult:
        data, error = _json_object(obs.view)
        if error:
            return CheckResult(self.name, False, error)
        missing = [key for key in self.required_keys if key not in data]
        if missing:
            return CheckResult(self.name, False, "missing keys: " + ", ".join(missing), {"missing": missing})
        return CheckResult(self.name, True, "output is a JSON object" +
                           (f" with {', '.join(self.required_keys)}" if self.required_keys else ""))


def _json_object(view: CallView) -> tuple[dict[str, Any] | None, str | None]:
    parsed = view.parsed
    if parsed is not None:
        if isinstance(parsed, dict):
            return parsed, None
        dump = getattr(parsed, "model_dump", None)
        if callable(dump):
            try:
                data = dump()
            except Exception as exc:  # noqa: BLE001
                return None, f"parsed value could not be read: {type(exc).__name__}"
            if isinstance(data, dict):
                return data, None
            return None, f"parsed value is {type(data).__name__}, expected an object"
        return None, f"parsed value is {type(parsed).__name__}, expected an object"
    text = view.text.strip()
    if not text:
        return None, "output is empty"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc.msg}"
    if not isinstance(data, dict):
        return None, f"JSON value is {type(data).__name__}, expected an object"
    return data, None


class ToolCalled:
    """A tool named ``name`` was called. ``arguments`` is an optional subset dict or a predicate ``dict -> bool``."""

    def __init__(self, name: str, *, arguments: dict[str, Any] | Callable[[dict[str, Any]], bool] | None = None,
                 check_name: str | None = None) -> None:
        if not name:
            raise ValueError("ToolCalled needs a tool name")
        self.tool_name = name
        self.arguments = arguments
        self.name = check_name or "tool_called"

    def run(self, obs: Observation) -> CheckResult:
        calls = [call for call in obs.view.tool_calls if call.name == self.tool_name]
        if not calls:
            seen = ", ".join(call.name for call in obs.view.tool_calls) or "none"
            return CheckResult(self.name, False, f"tool {self.tool_name!r} was not called (called: {seen})")
        if self.arguments is None:
            return CheckResult(self.name, True, f"tool {self.tool_name!r} was called")
        for call in calls:
            if _args_match(self.arguments, call.arguments):
                return CheckResult(self.name, True, f"tool {self.tool_name!r} was called with the expected arguments")
        return CheckResult(self.name, False, f"tool {self.tool_name!r} was called but arguments did not match")


def _args_match(expected: dict[str, Any] | Callable[[dict[str, Any]], bool], arguments: dict[str, Any]) -> bool:
    if callable(expected):
        return bool(expected(arguments))
    return all(arguments.get(key) == value for key, value in expected.items())


class ToolNotCalled:
    """``name`` was not called. With no name, no tool was called at all."""

    def __init__(self, name: str | None = None, *, check_name: str | None = None) -> None:
        self.tool_name = name
        self.name = check_name or "tool_not_called"

    def run(self, obs: Observation) -> CheckResult:
        calls = obs.view.tool_calls
        if self.tool_name is None:
            if calls:
                seen = ", ".join(call.name for call in calls)
                return CheckResult(self.name, False, f"tools were called: {seen}")
            return CheckResult(self.name, True, "no tools were called")
        if any(call.name == self.tool_name for call in calls):
            return CheckResult(self.name, False, f"tool {self.tool_name!r} was called")
        return CheckResult(self.name, True, f"tool {self.tool_name!r} was not called")


class CustomCheck:
    """An app predicate. Return ``True`` / ``False``, a ``CheckResult``, or a ``"fail: ..."`` string.

    A bare string that does not start with ``pass`` is a failure reason, so ``return "missing citation"`` fails.
    """

    def __init__(self, fn: Callable[[Observation], Any], *, name: str | None = None) -> None:
        if not callable(fn):
            raise TypeError("CustomCheck expects a callable")
        self.fn = fn
        self.name = name or getattr(fn, "__name__", None) or "custom"

    def run(self, obs: Observation) -> CheckResult:
        return verdict(self.fn(obs), self.name)


class LLMJudgeCheck:
    """A pluggable judge. Pass ``judge(observation)`` or a ``naip.llm.LLM`` via ``llm=``.

    The harness does not construct a client and does not call a model unless ``llm`` was passed, so unit
    tests inject a fake. ``llm.call`` is prompted with the rubric and the output, and the reply is read as
    JSON ``{"pass": bool, "reason": str}``, a parsed object, or a ``pass`` / ``fail`` string.
    """

    def __init__(self, rubric: str, *, judge: Callable[[Observation], Any] | None = None, llm: Any = None,
                 purpose: str = "eval-judge", name: str | None = None) -> None:
        if (judge is None) == (llm is None):
            raise ValueError("LLMJudgeCheck needs exactly one of judge= or llm=")
        if not isinstance(rubric, str) or not rubric.strip():
            raise ValueError("LLMJudgeCheck needs a rubric")
        self.rubric, self.judge, self.llm, self.purpose = rubric, judge, llm, purpose
        self.name = name or "llm_judge"

    def run(self, obs: Observation) -> CheckResult:
        if self.judge is not None:
            return verdict(self.judge(obs), self.name)
        prompt = (f"{self.rubric}\n\n--- output ---\n{obs.view.text}\n\n"
                  'Reply with JSON {"pass": true or false, "reason": "short reason"}.')
        return verdict(self.llm.call(self.purpose, prompt=prompt), self.name)
