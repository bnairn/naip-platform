"""OpenTelemetry tracing with LLM-aware spans, sent to Langfuse (OTLP) or any OTLP collector.

A RunContext is one unit of work (a chat turn, a scheduled job). Inside it, `run.tool(...)` and `run.llm(...)`
open child spans. Langfuse reads the `langfuse.*` and `gen_ai.*` attributes to show traces, tools and
generations with model, tokens and cost. Exceptions mark the span as an error and are re-raised.

Privacy: input/output text is attached only when NAIP_CAPTURE_PAYLOADS=true. Otherwise spans carry names,
counts, models, token usage, cost, latency and status.
"""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Self

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter
from opentelemetry.trace import Status, StatusCode

from naip.obs import events
from naip.obs.settings import ObsSettings

log = logging.getLogger("naip.obs")

_lock = threading.Lock()
_provider: TracerProvider | None = None
_settings: ObsSettings | None = None

SINKS = ("none", "stdout", "otlp", "langfuse")


def _exporter(s: ObsSettings) -> SpanExporter | None:
    if s.sink not in SINKS:
        log.warning("naip.obs: unrecognised NAIP_TRACE_SINK %r (accepted: %s); tracing disabled",
                    s.sink, ", ".join(SINKS))
        return None
    if s.sink == "stdout":
        return ConsoleSpanExporter()
    if s.sink in ("langfuse", "otlp"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        if s.sink == "langfuse":
            if not (s.langfuse_public_key and s.langfuse_secret_key):
                log.warning("naip.obs: Langfuse sink selected but keys are missing; tracing disabled")
                return None
            auth = base64.b64encode(f"{s.langfuse_public_key}:{s.langfuse_secret_key}".encode()).decode()
            return OTLPSpanExporter(endpoint=f"{s.langfuse_base_url}/api/public/otel/v1/traces",
                                    headers={"Authorization": f"Basic {auth}"}, timeout=10)
        return OTLPSpanExporter(endpoint=s.otlp_endpoint) if s.otlp_endpoint else OTLPSpanExporter()
    return None


def configure(service: str | None = None, json_logs: bool | None = None, *, logs: bool = True,
              exporter: SpanExporter | None = None, settings: ObsSettings | None = None) -> ObsSettings:
    """Set up logs and tracing once at startup. Safe to call more than once (later calls are ignored).

    logs=False leaves the app's own logging untouched (tracing only), for apps that already configure logging.
    """
    global _provider, _settings
    from naip.obs.logs import configure_logging

    with _lock:
        if _settings is not None:
            return _settings
        s = settings or ObsSettings.from_env(service)
        if logs:
            configure_logging(s.service, json_logs)
        exp = exporter or _exporter(s)
        if exp is not None:
            provider = TracerProvider(resource=Resource.create({
                "service.name": s.service, "deployment.environment": s.environment}))
            provider.add_span_processor(BatchSpanProcessor(exp, schedule_delay_millis=2000))
            trace.set_tracer_provider(provider)
            _provider = provider
        _settings = s
        ev = events.configure_events(s)
        log.info("naip.obs configured: service=%s sink=%s payloads=%s events=%s", s.service,
                 s.sink if exp is not None else "none", s.capture_payloads, ev)
        return s


def flush(timeout_millis: int = 5000) -> None:
    if _provider is not None:
        _provider.force_flush(timeout_millis)
    events.flush(timeout_millis)


def _tracer() -> trace.Tracer:
    return trace.get_tracer("naip.obs", "0.1.0")


def _capture() -> bool:
    return bool(_settings and _settings.capture_payloads)


def current_span_ids() -> tuple[str | None, str | None]:
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None, None
    return format(ctx.trace_id, "032x"), format(ctx.span_id, "016x")


def current_trace_id() -> str | None:
    return current_span_ids()[0]


def _attrs(span: trace.Span, values: dict[str, Any], prefix: str = "langfuse.observation.metadata.") -> None:
    for k, v in values.items():
        if v is None:
            continue
        span.set_attribute(prefix + k, v if isinstance(v, (str, bool, int, float)) else json.dumps(v, default=str))


class _Span:
    def __init__(self, span: trace.Span) -> None:
        self.span = span

    def set(self, **values: Any) -> None:
        """Attach small, non-sensitive facts (counts, ids, flags) as metadata."""
        _attrs(self.span, values)

    def input(self, value: Any) -> None:
        if _capture():
            self.span.set_attribute("langfuse.observation.input", json.dumps(value, default=str)[:50000])

    def output(self, value: Any) -> None:
        if _capture():
            self.span.set_attribute("langfuse.observation.output", json.dumps(value, default=str)[:50000])


class LLMCall(_Span):
    def __init__(self, span: trace.Span, model: str) -> None:
        super().__init__(span)
        self.model = model
        self.usage: dict[str, Any] = {}

    def record_usage(self, usage: Any, model: str | None = None, cost_usd: float | None = None) -> float | None:
        """Accepts an Anthropic or OpenAI usage object (or dict). Sets tokens and, with naip-cost, cost.

        `cost_usd` is a provider-reported charge (e.g. OpenRouter's usage.cost); it wins over the price table."""
        from naip.obs import pricing

        model = model or self.model
        if pricing.available():
            u = pricing.normalize_usage(usage)
            inp, out, read = u.input_tokens, u.output_tokens, u.cache_read_tokens
            write = u.cache_write_5m_tokens + u.cache_write_1h_tokens
            cost = pricing.compute_cost(model, u) if pricing.price_for(model) else None
        else:
            def get(*names: str) -> int:
                for n in names:
                    v = usage.get(n) if isinstance(usage, dict) else getattr(usage, n, None)
                    if v:
                        return int(v)
                return 0
            inp, out = get("input_tokens", "prompt_tokens"), get("output_tokens", "completion_tokens")
            read, write, cost = get("cache_read_input_tokens"), get("cache_creation_input_tokens"), None
        if cost_usd is not None:
            cost = float(cost_usd)
        s = self.span
        s.set_attribute("gen_ai.response.model", model)
        s.set_attribute("gen_ai.usage.input_tokens", inp)
        s.set_attribute("gen_ai.usage.output_tokens", out)
        s.set_attribute("langfuse.observation.usage_details", json.dumps(
            {"input": inp, "output": out, "cache_read_input_tokens": read, "cache_creation_input_tokens": write}))
        if cost is not None:
            s.set_attribute("langfuse.observation.cost_details", json.dumps({"total": cost}))
            s.set_attribute("naip.cost_usd", cost)
        self.usage = {"model": model, "tokens_in": inp, "tokens_out": out, "tokens_cache_read": read,
                      "tokens_cache_write": write, "cost_usd": cost}
        return cost


class RunContext(_Span):
    """One unit of work, e.g. RunContext("chat", session="D123", user="bryan")."""

    def __init__(self, name: str, *, session: str | None = None, user: str | None = None,
                 tags: list[str] | None = None, **metadata: Any) -> None:
        self.name, self.session, self.user, self.tags, self.metadata = name, session, user, tags, metadata
        self._cm = None

    def __enter__(self) -> Self:
        self._t0 = time.monotonic()
        self._cm = _tracer().start_as_current_span(self.name, record_exception=False, set_status_on_exception=False)
        super().__init__(self._cm.__enter__())
        s = self.span
        s.set_attribute("langfuse.trace.name", self.name)
        if self.session:
            s.set_attribute("langfuse.session.id", self.session)
        if self.user:
            s.set_attribute("langfuse.user.id", self.user)
        if self.tags:
            s.set_attribute("langfuse.trace.tags", self.tags)
        if _settings:
            s.set_attribute("langfuse.environment", _settings.environment)
        _attrs(s, self.metadata)
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.span.record_exception(exc)
            self.span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            self.span.set_attribute("langfuse.observation.level", "ERROR")
        trace_id = current_trace_id()
        self._cm.__exit__(exc_type, exc, tb)
        events.emit("run", name=self.name, status="error" if exc is not None else "ok",
                    error_type=type(exc).__name__ if exc is not None else None,
                    duration_s=round(time.monotonic() - self._t0, 3), trace_id=trace_id)
        if _settings and _settings.serverless:
            flush()
        return False  # never swallow

    def tool(self, name: str, **metadata: Any):
        return tool(name, **metadata)

    def step(self, name: str, **metadata: Any):
        return step(name, **metadata)

    def llm(self, model: str, purpose: str | None = None, **metadata: Any):
        return llm(model, purpose, **metadata)


def _child_event(kind: str, name: str, wrapper: _Span, err: BaseException | None, t0: float) -> None:
    fields: dict[str, Any] = {"name": name, "status": "error" if err is not None else "ok",
                              "error_type": type(err).__name__ if err is not None else None,
                              "duration_s": round(time.monotonic() - t0, 3), "trace_id": current_trace_id()}
    if kind == "generation":
        fields["model"] = getattr(wrapper, "model", None)
        fields.update(getattr(wrapper, "usage", {}) or {})
        events.emit("llm", purpose=name, **fields)
    elif kind == "tool":
        events.emit("tool", **fields)


@contextmanager
def _child(name: str, kind: str, cls=_Span, **extra):
    t0 = time.monotonic()
    with _tracer().start_as_current_span(name, record_exception=False, set_status_on_exception=False) as span:
        span.set_attribute("langfuse.observation.type", kind)
        wrapper = cls(span, **extra)
        try:
            yield wrapper
        except BaseException as e:
            span.record_exception(e)
            span.set_status(Status(StatusCode.ERROR, type(e).__name__))
            span.set_attribute("langfuse.observation.level", "ERROR")
            _child_event(kind, name, wrapper, e, t0)
            raise
        _child_event(kind, name, wrapper, None, t0)


@contextmanager
def tool(name: str, **metadata: Any):
    """A tool call under whatever span is current (a RunContext, or nothing: then it's a no-op root)."""
    with _child(name, "tool") as t:
        t.set(**metadata)
        yield t


@contextmanager
def step(name: str, **metadata: Any):
    with _child(name, "span") as t:
        t.set(**metadata)
        yield t


@contextmanager
def llm(model: str, purpose: str | None = None, **metadata: Any):
    """An LLM call under whatever span is current. Call `.record_usage(resp.usage)` on the yielded object."""
    with _child(purpose or "llm", "generation", LLMCall, model=model) as call:
        call.span.set_attribute("gen_ai.request.model", model)
        call.span.set_attribute("langfuse.observation.model.name", model)
        call.set(**metadata)
        yield call
