"""Shared fixtures: in-memory spans and events, and a clean truncation state per test. No network."""

from __future__ import annotations

import sys

import pytest
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from naip.embeddings import _truncate
from naip.obs import events, tracing
from naip.obs.settings import ObsSettings


@pytest.fixture(autouse=True)
def _clean_truncation(monkeypatch):
    # A real tiktoken would download its vocabulary; tests install a fake one where they need it.
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    monkeypatch.setattr(_truncate, "_encodings", {})
    monkeypatch.setattr(_truncate, "_warned", False)


def obs_settings(capture: bool = False) -> ObsSettings:
    s = ObsSettings.from_env("embed-test")
    return s.__class__(**{**s.__dict__, "capture_payloads": capture, "serverless": False})


@pytest.fixture()
def spans(monkeypatch):
    exp = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": "embed-test"}))
    provider.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(tracing, "_provider", provider)
    monkeypatch.setattr(tracing, "_settings", obs_settings())
    monkeypatch.setattr(tracing, "_tracer", lambda: provider.get_tracer("t"))
    return exp


@pytest.fixture()
def llm_events(monkeypatch):
    """Returns a function that flushes and gives the attributes of every `llm` event so far."""
    monkeypatch.setattr(events, "_provider", None)
    mem = InMemoryLogRecordExporter()
    assert events.configure_events(obs_settings(), exporter=mem)

    def read(kind: str = "llm") -> list[dict]:
        events.flush()
        recs = [r.log_record if hasattr(r, "log_record") else r for r in mem.get_finished_logs()]
        return [dict(r.attributes) for r in recs if dict(r.attributes).get("event") == kind]

    yield read
    monkeypatch.setattr(events, "_provider", None)
