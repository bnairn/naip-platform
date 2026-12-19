"""LLM: the one way apps call a model.

    llm = LLM.from_env()                       # NAIP_LLM_BACKEND / NAIP_LLM_MODEL / NAIP_LLM_FALLBACK_MODELS ...
    r = llm.call("summarise", prompt="...", max_tokens=2000)
    r = llm.call("extract", messages=[...], output=MyModel)   # r.parsed is a validated MyModel

Every attempt is an LLM span (naip-obs): tokens, cost, latency, errors. Policy:
- retryable failures (rate limit, overload, network, after the SDK's own retries) -> next fallback model
- refusal -> next fallback model; Refused if the whole chain declines
- max_tokens -> TruncatedResponse immediately (a cut-off answer is never returned or parsed)
- structured output that fails validation -> one retry on the same model, then InvalidOutput
- budget guard (naip-cost) is checked before the call; spend is recorded in the ledger after
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from naip import obs
from naip.config import env_float, env_int, env_list, env_str, names
from naip.llm.backends import STOP_REFUSED, STOP_TRUNCATED, AnthropicBackend, OpenAIBackend, Raw
from naip.llm.errors import InvalidOutput, ModelUnavailable, Refused, TruncatedResponse

_log = logging.getLogger("naip.llm")
_RETRYABLE_NAMES = {"APIConnectionError", "APITimeoutError"}


def is_retryable(exc: BaseException) -> bool:
    """SDK-agnostic: works for anthropic and openai exceptions (both carry status_code)."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status in (408, 409, 429) or status >= 500
    return type(exc).__name__ in _RETRYABLE_NAMES


@dataclass
class Result:
    text: str
    parsed: Any
    model: str
    stop_reason: str | None
    usage: Any
    cost_usd: float | None
    purpose: str
    tried: list[str] = field(default_factory=list)   # models attempted, in order
    response: Any = None                              # the provider's raw response


class Stream:
    """Iterate for text deltas. When iteration ends, `.result` holds the Result (text, usage, cost, model)."""

    def __init__(self) -> None:
        self.result: Result | None = None
        self._it: Any = iter(())

    def __iter__(self) -> Any:
        return self._it

    @property
    def text(self) -> str:
        """Drain the stream and return the full text."""
        for _ in self:
            pass
        return self.result.text if self.result else ""


class LLM:
    def __init__(self, backend: Any, model: str, *, fallback_models: Sequence[str] = (), app: str | None = None,
                 ledger: Any = None, budget: Any = None, effort: str | None = None,
                 default_max_tokens: int | None = 16000) -> None:
        self.backend, self.model, self.fallback_models = backend, model, list(fallback_models)
        self.app, self.ledger, self.budget, self.effort = app, ledger, budget, effort
        self.default_max_tokens = default_max_tokens

    @classmethod
    def from_env(cls, *, client: Any = None, **overrides: Any) -> LLM:
        """NAIP_LLM_BACKEND=anthropic|openrouter|openai|ollama (default anthropic), NAIP_LLM_MODEL,
        NAIP_LLM_FALLBACK_MODELS (comma list), NAIP_LLM_EFFORT, NAIP_LLM_TIMEOUT (s), NAIP_LLM_MAX_RETRIES,
        NAIP_LLM_BASE_URL (openai/ollama). App name defaults to NAIP_WORKLOAD."""
        name = (overrides.pop("backend", None) or env_str(names.NAIP_LLM_BACKEND, "anthropic")).lower()
        timeout = env_float(names.NAIP_LLM_TIMEOUT, 600.0)   # a bad value raises ConfigError (a ValueError)
        retries = env_int(names.NAIP_LLM_MAX_RETRIES, 2)
        if name == "anthropic":
            backend: Any = AnthropicBackend(client, max_retries=retries, timeout=timeout)
            default_model = "claude-opus-5-5"
        elif name in ("openrouter", "openai", "ollama"):
            base = env_str(names.NAIP_LLM_BASE_URL) or ("http://localhost:11434/v1" if name == "ollama" else None)
            key = "ollama" if name == "ollama" else None
            backend = OpenAIBackend(client, name=name, base_url=base, api_key=key, max_retries=retries,
                                    timeout=timeout)
            default_model = ""
        else:
            raise ValueError(f"NAIP_LLM_BACKEND={name!r}: expected anthropic, openrouter, openai or ollama")
        model = overrides.pop("model", None) or env_str(names.NAIP_LLM_MODEL) or default_model
        if not model:
            raise ValueError(f"NAIP_LLM_MODEL is required for the {name} backend")
        fallbacks = overrides.pop("fallback_models", None)
        if fallbacks is None:
            fallbacks = env_list(names.NAIP_LLM_FALLBACK_MODELS)
        overrides.setdefault("effort", env_str(names.NAIP_LLM_EFFORT))
        overrides.setdefault("app", env_str(names.NAIP_WORKLOAD))
        return cls(backend, model, fallback_models=fallbacks, **overrides)

    # ------------------------------------------------------------------ call
    def call(self, purpose: str, messages: list | None = None, *, prompt: str | None = None,
             system: str | list | None = None, model: str | None = None, max_tokens: int | None = None,
             output: type[BaseModel] | None = None, effort: str | None = None,
             fallback_models: Sequence[str] | None = None, user: str | None = None,
             raise_on_truncation: bool = True, **extra: Any) -> Result:
        if (messages is None) == (prompt is None):
            raise ValueError("pass exactly one of messages= or prompt=")
        if prompt is not None:
            messages = [{"role": "user", "content": prompt}]
        if self.budget is not None:
            self.budget.check()       # raises naip.cost.BudgetExceeded at the hard cap
        chain = [model or self.model] + list(self.fallback_models if fallback_models is None else fallback_models)
        req = {"system": system, "messages": messages, "max_tokens": max_tokens if max_tokens is not None else self.default_max_tokens,
               "output": output, "effort": effort or self.effort, **extra}
        tried: list[str] = []
        last_exc: BaseException | None = None
        for i, m in enumerate(chain):
            tried.append(m)
            try:
                raw = self._attempt(purpose, m, req, user, raise_on_truncation)
            except Refused as e:
                last_exc = e
                continue
            except TruncatedResponse:
                raise
            except InvalidOutput:
                raise
            except Exception as e:
                if not is_retryable(e):
                    raise
                last_exc = e
                continue
            return Result(raw.text, raw.parsed, raw.model, raw.stop_reason, raw.usage, raw.cost_usd, purpose,
                          tried, raw.response)
        if isinstance(last_exc, Refused):
            raise Refused(f"every model declined: {', '.join(tried)}", model=tried[-1], purpose=purpose)
        raise ModelUnavailable(f"no model available ({', '.join(tried)}): {type(last_exc).__name__}",
                               model=tried[-1], purpose=purpose) from last_exc

    def stream(self, purpose: str, messages: list | None = None, *, prompt: str | None = None,
               system: str | list | None = None, model: str | None = None, max_tokens: int | None = None,
               effort: str | None = None, fallback_models: Sequence[str] | None = None, user: str | None = None,
               raise_on_truncation: bool = True, **extra: Any) -> Stream:
        """Streamed text. Fallback models apply only until the first token; after that, errors raise.

            s = llm.stream("chat", messages=history)
            for delta in s: send(delta)
            s.result.cost_usd
        """
        if (messages is None) == (prompt is None):
            raise ValueError("pass exactly one of messages= or prompt=")
        if prompt is not None:
            messages = [{"role": "user", "content": prompt}]
        if self.budget is not None:
            self.budget.check()
        chain = [model or self.model] + list(self.fallback_models if fallback_models is None else fallback_models)
        req = {"system": system, "messages": messages, "max_tokens": max_tokens if max_tokens is not None else self.default_max_tokens,
               "effort": effort or self.effort, **extra}
        st = Stream()
        st._it = self._stream_gen(st, purpose, chain, req, user, raise_on_truncation)
        return st

    def _stream_gen(self, st: Stream, purpose: str, chain: list[str], req: dict, user: str | None,
                    raise_on_truncation: bool) -> Any:
        tried: list[str] = []
        last_exc: BaseException | None = None
        for m in chain:
            tried.append(m)
            started = False
            try:
                with obs.llm(m, purpose, backend=getattr(self.backend, "name", None), stream=True) as span:
                    raw: Raw | None = None
                    for item in self.backend.stream(model=m, **req):
                        if isinstance(item, Raw):
                            raw = item
                            break
                        started = True
                        yield item
                    if raw is None:
                        raise ModelUnavailable(f"{m}: stream ended without a final message", model=m, purpose=purpose)
                    span.record_usage(raw.usage, raw.model, cost_usd=raw.cost_usd)
                    self._record_spend(raw, purpose, user)
                    if raw.stop == STOP_REFUSED:
                        raise Refused(f"{m} declined {purpose!r}", model=m, purpose=purpose)
                    if raw.stop == STOP_TRUNCATED and raise_on_truncation:
                        raise TruncatedResponse(f"{m} hit max_tokens={req['max_tokens']} for {purpose!r}",
                                                model=m, purpose=purpose)
                    st.result = Result(raw.text, None, raw.model, raw.stop_reason, raw.usage, raw.cost_usd,
                                       purpose, list(tried), raw.response)
                    return
            except Refused as e:
                if started:
                    raise
                last_exc = e
                continue
            except TruncatedResponse:
                raise
            except Exception as e:
                if started or not is_retryable(e):
                    raise
                last_exc = e
                continue
        if isinstance(last_exc, Refused):
            raise Refused(f"every model declined: {', '.join(tried)}", model=tried[-1], purpose=purpose)
        raise ModelUnavailable(f"no model available ({', '.join(tried)}): {type(last_exc).__name__}",
                               model=tried[-1], purpose=purpose) from last_exc

    def _attempt(self, purpose: str, model: str, req: dict, user: str | None,
                 raise_on_truncation: bool = True) -> Raw:
        """One model: one call, plus one retry if structured output fails validation."""
        for attempt in (1, 2):
            try:
                with obs.llm(model, purpose, backend=getattr(self.backend, "name", None), attempt=attempt) as span:
                    raw = self.backend.complete(model=model, **req)
                    span.record_usage(raw.usage, raw.model, cost_usd=raw.cost_usd)
                    self._record_spend(raw, purpose, user)
                    if raw.stop == STOP_TRUNCATED and (raise_on_truncation or req.get("output") is not None):
                        raise TruncatedResponse(f"{model} hit max_tokens={req['max_tokens']} for {purpose!r}",
                                                model=model, purpose=purpose)
                    if raw.stop == STOP_REFUSED:
                        raise Refused(f"{model} declined {purpose!r}", model=model, purpose=purpose)
                    # Validate only here, after usage, spend and the stop reason: a cut-off answer is
                    # TruncatedResponse and a declined one Refused, never a validation error (#103).
                    output = req.get("output")
                    if output is not None and raw.parsed is None:
                        raw.parsed = output.model_validate_json(raw.text)
                    return raw
            except (InvalidOutput, ValueError) as e:   # pydantic ValidationError and JSON errors are ValueErrors
                if attempt == 2:
                    raise InvalidOutput(f"{model}: structured output invalid twice for {purpose!r}: "
                                        f"{type(e).__name__}", model=model, purpose=purpose) from e
        raise AssertionError("unreachable")

    def _record_spend(self, raw: Raw, purpose: str, user: str | None) -> None:
        if self.ledger is None:
            return
        try:
            self.ledger.record(raw.model, raw.usage, app=self.app, feature=purpose, user=user,
                               run_id=obs.current_trace_id(), cost_usd=raw.cost_usd)
        except Exception:  # noqa: BLE001 - spend accounting must never break the call
            _log.warning("naip-llm: ledger.record failed", exc_info=True)
