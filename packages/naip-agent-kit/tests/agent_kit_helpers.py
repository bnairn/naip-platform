"""Shared helpers for the naip-agent-kit tests (a unique module name: other packages have a conftest.py)."""

from __future__ import annotations

from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from naip.obs import events, tracing
from naip.obs.settings import ObsSettings

SHAPES = ["anthropic", "openai"]
SENTINEL = "SENTINEL-7f3a"


def obs_settings(capture: bool = False) -> ObsSettings:
    return ObsSettings(service="test-app", environment="test", sink="stdout", capture_payloads=capture,
                       serverless=False, otlp_endpoint=None, langfuse_base_url=None, langfuse_public_key=None,
                       langfuse_secret_key=None, workload="test-app")


def install_spans(monkeypatch, capture: bool = False) -> InMemorySpanExporter:
    exp = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": "test-app"}))
    provider.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(tracing, "_provider", provider)
    monkeypatch.setattr(tracing, "_settings", obs_settings(capture))
    monkeypatch.setattr(tracing, "_tracer", lambda: provider.get_tracer("t"))
    return exp


def install_events(monkeypatch) -> InMemoryLogRecordExporter:
    monkeypatch.setattr(events, "_provider", None)
    monkeypatch.setattr(events, "_logger", None)
    mem = InMemoryLogRecordExporter()
    assert events.configure_events(obs_settings(), exporter=mem)
    return mem


def event_records(mem: InMemoryLogRecordExporter, name: str | None = None) -> list[dict]:
    events.flush()
    recs = [dict((r.log_record if hasattr(r, "log_record") else r).attributes) for r in mem.get_finished_logs()]
    return [r for r in recs if name is None or r["event"] == name]


def tool_results(shape: str, messages: list) -> list[tuple]:
    """(call id, content, is_error) for every tool result in the conversation, in order."""
    out = []
    for m in messages:
        if shape == "anthropic" and m["role"] == "user" and isinstance(m["content"], list):
            out += [(b["tool_use_id"], b["content"], b.get("is_error", False))
                    for b in m["content"] if b.get("type") == "tool_result"]
        elif shape == "openai" and m["role"] == "tool":
            out.append((m["tool_call_id"], m["content"], None))
    return out


def offers_tools(request: dict) -> bool:
    tc = request.get("tool_choice")
    return bool(request.get("tools")) and not (isinstance(tc, dict) and tc.get("type") == "none")
