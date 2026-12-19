"""Provider backends. Each turns one request into a `Raw` answer; the LLM class does policy (fallback, guardrails)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from naip.config import env_str, names
from naip.cost import compute_cost, pricing

STOP_OK, STOP_TRUNCATED, STOP_REFUSED = "ok", "truncated", "refused"


@dataclass
class Raw:
    text: str
    parsed: Any
    stop: str              # ok | truncated | refused
    stop_reason: str | None
    usage: Any
    model: str
    cost_usd: float | None = None   # provider-reported charge; else priced from tokens (see __post_init__)
    response: Any = None
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Anthropic reports no per-call charge, so callers that read Result.cost_usd saw None and the
        # Chief of Staff eval's $3 guard could never trip (2026-12-13). Price from the token counts when
        # the model is in naip-cost's table; unknown models (e.g. local Ollama) stay None.
        if self.cost_usd is None and self.usage is not None and self.model and pricing.price_for(self.model):
            self.cost_usd = float(compute_cost(self.model, self.usage))
            self.extra.setdefault("cost_source", "price_table")


# Models that accept Anthropic's server-side refusal fallback (`fallbacks: "default"`).
SERVER_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1",
                          "claude-fable-5-2"}
SERVER_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicBackend:
    """Direct to Anthropic via the official SDK (SDK retries + timeouts apply first).

    With `server_fallback` (default on), requests to models in SERVER_FALLBACK_MODELS go through the beta
    endpoint with `fallbacks="default"`: a policy decline is re-run on a fallback model inside the same call."""

    name = "anthropic"

    def __init__(self, client: Any = None, *, max_retries: int = 2, timeout: float = 600.0,
                 server_fallback: bool = True) -> None:
        if client is None:
            import anthropic
            client = anthropic.Anthropic(max_retries=max_retries, timeout=timeout)
        self.client, self.server_fallback = client, server_fallback

    def _prepare(self, model: str, system: Any, messages: list, max_tokens: int, effort: str | None,
                 extra: dict) -> tuple[Any, dict]:
        kw: dict[str, Any] = {"model": model, "max_tokens": max_tokens or 16000, "messages": messages, **extra}
        if system:
            kw["system"] = system
        if effort:
            kw["output_config"] = {**kw.get("output_config", {}), "effort": effort}
        beta = "betas" in kw or "fallbacks" in kw
        if self.server_fallback and model in SERVER_FALLBACK_MODELS and "fallbacks" not in kw:
            kw["betas"] = [*kw.get("betas", []), SERVER_FALLBACK_BETA]
            kw["fallbacks"] = "default"
            beta = True
        return (self.client.beta.messages if beta else self.client.messages), kw

    @staticmethod
    def _raw(resp: Any, model: str) -> Raw:
        text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
        reason = resp.stop_reason
        stop = STOP_TRUNCATED if reason == "max_tokens" else STOP_REFUSED if reason == "refusal" else STOP_OK
        return Raw(text, None, stop, reason, resp.usage, getattr(resp, "model", None) or model, response=resp)

    def stream(self, *, model: str, system: str | list | None, messages: list, max_tokens: int,
               effort: str | None, **extra: Any) -> Iterator[str | Raw]:
        """Yields text deltas, then one final Raw."""
        api, kw = self._prepare(model, system, messages, max_tokens, effort, extra)
        with api.stream(**kw) as s:
            yield from s.text_stream
            final = s.get_final_message()
        yield self._raw(final, model)

    def complete(self, *, model: str, system: str | list | None, messages: list, max_tokens: int,
                 output: type[BaseModel] | None, effort: str | None, **extra: Any) -> Raw:
        """With `output`, the schema goes in `output_config.format` and `parsed` stays None: the LLM class
        validates the text only after it has recorded usage and checked the stop reason. The SDK's `parse()`
        validated inside the call, so a cut-off or refused answer raised a ValidationError instead (#103)."""
        api, kw = self._prepare(model, system, messages, max_tokens, effort, extra)
        if output is not None:
            from anthropic import transform_schema
            fmt = {"type": "json_schema", "schema": transform_schema(output)}
            kw["output_config"] = {**kw.get("output_config", {}), "format": fmt}
        return self._raw(api.create(**kw), model)


def _flatten(content: Any) -> Any:
    """Anthropic-style text blocks -> plain string for chat-completions providers.

    A list stays structured when any block is non-text or carries ``cache_control``
    (Anthropic prompt caching). Joining those would drop the marker before the
    request is sent. Text-only blocks without ``cache_control`` are still joined;
    plain strings pass through unchanged.
    """
    if isinstance(content, list) and all(_is_uncached_text(b) for b in content):
        return "\n".join(b["text"] for b in content)
    return content


def _is_uncached_text(block: Any) -> bool:
    return isinstance(block, dict) and block.get("type") == "text" and "cache_control" not in block


class OpenAIBackend:
    """Any OpenAI-compatible API: OpenRouter (default base URL), OpenAI, Ollama."""

    def __init__(self, client: Any = None, *, name: str = "openrouter", base_url: str | None = None,
                 api_key: str | None = None, max_retries: int = 2, timeout: float = 600.0) -> None:
        self.name = name
        if client is None:
            import openai
            if name == "openrouter":
                base_url = base_url or env_str(names.OPENROUTER_BASE_URL, "https://openrouter.ai/api/v1")
                api_key = api_key or env_str(names.OPENROUTER_API_KEY)
            client = openai.OpenAI(base_url=base_url, api_key=api_key, max_retries=max_retries, timeout=timeout)
        self.client = client

    def _prepare(self, model: str, system: Any, messages: list, max_tokens: int, effort: str | None,
                 extra: dict) -> dict:
        msgs = ([{"role": "system", "content": _flatten(system)}] if system else []) + [
            {**m, "content": _flatten(m.get("content"))} for m in messages]
        kw: dict[str, Any] = {"model": model, "messages": msgs, **extra}
        if max_tokens is not None:
            kw["max_tokens"] = max_tokens
        body = dict(kw.pop("extra_body", {}) or {})
        if self.name == "openrouter":
            body.setdefault("usage", {"include": True})          # provider-reported cost per call
            if effort:
                body.setdefault("reasoning", {"effort": effort})
        if body:
            kw["extra_body"] = body
        return kw

    @staticmethod
    def _stop(reason: str | None, refusal: Any = None) -> str:
        if (isinstance(refusal, str) and refusal) or reason == "content_filter":
            return STOP_REFUSED
        return STOP_TRUNCATED if reason == "length" else STOP_OK

    @staticmethod
    def _cost(usage: Any) -> float | None:
        cost = getattr(usage, "cost", None)
        if not isinstance(cost, (int, float)):
            extra = getattr(usage, "model_extra", None)
            cost = extra.get("cost") if isinstance(extra, dict) else None
        return float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None

    def stream(self, *, model: str, system: str | list | None, messages: list, max_tokens: int,
               effort: str | None, **extra: Any) -> Iterator[str | Raw]:
        """Yields text deltas, then one final Raw (usage from the last chunk via include_usage)."""
        kw = self._prepare(model, system, messages, max_tokens, effort, extra)
        kw["stream"] = True
        kw.setdefault("stream_options", {"include_usage": True})
        parts: list[str] = []
        reason, refusal, usage, served = None, None, None, model
        for chunk in self.client.chat.completions.create(**kw):
            served = getattr(chunk, "model", None) or served
            if getattr(chunk, "usage", None) is not None:
                usage = chunk.usage
            for ch in getattr(chunk, "choices", None) or []:
                delta = getattr(ch, "delta", None)
                if delta is not None:
                    r = getattr(delta, "refusal", None)
                    refusal = refusal or (r if isinstance(r, str) else None)
                    if isinstance(getattr(delta, "content", None), str) and delta.content:
                        parts.append(delta.content)
                        yield delta.content
                fr = getattr(ch, "finish_reason", None)
                reason = fr if isinstance(fr, str) else reason
        yield Raw("".join(parts), None, self._stop(reason, refusal), reason, usage, served,
                  cost_usd=self._cost(usage))

    def complete(self, *, model: str, system: str | list | None, messages: list, max_tokens: int,
                 output: type[BaseModel] | None, effort: str | None, **extra: Any) -> Raw:
        kw = self._prepare(model, system, messages, max_tokens, effort, extra)
        if output is not None:
            kw["response_format"] = {"type": "json_schema", "json_schema": {
                "name": output.__name__, "schema": output.model_json_schema()}}
        resp = self.client.chat.completions.create(**kw)
        choice = resp.choices[0]
        text = choice.message.content or ""
        reason = choice.finish_reason
        stop = self._stop(reason, getattr(choice.message, "refusal", None))
        # `parsed` stays None: the LLM class validates after recording usage, so an invalid answer is still billed.
        return Raw(text, None, stop, reason, resp.usage, getattr(resp, "model", None) or model,
                   cost_usd=self._cost(resp.usage), response=resp)
