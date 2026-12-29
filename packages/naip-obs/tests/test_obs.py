"""naip-obs: span tree, LLM usage/cost, privacy defaults, errors, JSON logs. In-memory exporter, no network."""

import json
import logging

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from naip.obs import RunContext, cost_usd, tracing
from naip.obs.logs import JsonFormatter
from naip.obs.settings import ObsSettings


def settings(**kw):
    base = {"service": "test-app", "environment": "test", "sink": "stdout", "capture_payloads": False, "serverless": True,
                "otlp_endpoint": None, "langfuse_base_url": None, "langfuse_public_key": None, "langfuse_secret_key": None}
    return ObsSettings(**{**base, **kw})


@pytest.fixture()
def spans(monkeypatch):
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    exp = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": "test-app"}))
    provider.add_span_processor(SimpleSpanProcessor(exp))
    monkeypatch.setattr(tracing, "_provider", provider)
    monkeypatch.setattr(tracing, "_settings", settings())
    monkeypatch.setattr(tracing, "_tracer", lambda: provider.get_tracer("t"))
    yield exp
    trace  # noqa: B018


def by_name(exp):
    return {s.name: s for s in exp.get_finished_spans()}


def test_run_with_tool_and_llm_builds_a_tree_with_usage_and_cost(spans):
    usage = {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 5000}
    with RunContext("chat", session="D1", user="bryan", channel="dm") as run, \
            run.tool("search_work", results=12), run.llm("claude-opus-5-5", purpose="answer") as call:
        assert call.record_usage(usage) == pytest.approx((1000 * 4 + 200 * 20 + 5000 * 0.20) / 1e6)
    s = by_name(spans)
    root, tool, gen = s["chat"], s["search_work"], s["answer"]
    assert tool.parent.span_id == root.context.span_id and gen.parent.span_id == tool.context.span_id
    assert root.attributes["langfuse.trace.name"] == "chat" and root.attributes["langfuse.session.id"] == "D1"
    assert root.attributes["langfuse.observation.metadata.channel"] == "dm"
    assert tool.attributes["langfuse.observation.type"] == "tool"
    assert gen.attributes["langfuse.observation.type"] == "generation"
    assert gen.attributes["gen_ai.usage.input_tokens"] == 1000 and gen.attributes["gen_ai.request.model"] == "claude-opus-5-5"
    assert json.loads(gen.attributes["langfuse.observation.cost_details"])["total"] > 0


def test_payloads_are_not_captured_unless_enabled(spans, monkeypatch):
    with RunContext("job") as run:
        run.input({"prompt": "very private text"})
        run.output("private answer")
    assert not any("private" in str(v) for v in by_name(spans)["job"].attributes.values())
    monkeypatch.setattr(tracing, "_settings", settings(capture_payloads=True))
    with RunContext("job2") as run:
        run.input({"prompt": "ok to keep"})
    assert "ok to keep" in by_name(spans)["job2"].attributes["langfuse.observation.input"]


def test_errors_mark_spans_and_propagate(spans):
    with pytest.raises(ValueError), RunContext("job") as run, run.step("parse"):
        raise ValueError("bad")
    s = by_name(spans)
    assert s["parse"].status.status_code.name == "ERROR" and s["job"].status.status_code.name == "ERROR"
    assert s["job"].attributes["langfuse.observation.level"] == "ERROR"


def test_unknown_model_records_tokens_without_cost(spans):
    with RunContext("j") as run, run.llm("x-ai/mystery-model") as call:
        assert call.record_usage({"prompt_tokens": 10, "completion_tokens": 5}) is None
    gen = by_name(spans)["llm"]
    assert gen.attributes["gen_ai.usage.input_tokens"] == 10 and "langfuse.observation.cost_details" not in gen.attributes


def test_cost_table():
    assert cost_usd("claude-sonnet-5-5", 1_000_000, 1_000_000) == 12.0
    assert cost_usd("claude-haiku-4-5", 0, 0, cache_read_tokens=1_000_000) == pytest.approx(0.1)
    assert cost_usd("unknown") is None


def test_json_logs_carry_trace_ids_and_extra_fields(spans):
    rec = logging.LogRecord("app", logging.INFO, "", 0, "hello %s", ("world",), None)
    rec.job = "draft"
    with RunContext("job"):
        out = json.loads(JsonFormatter("svc").format(rec))
    assert out["message"] == "hello world" and out["job"] == "draft" and len(out["trace_id"]) == 32


def test_langfuse_sink_without_keys_disables_tracing():
    assert tracing._exporter(settings(sink="langfuse")) is None
    assert tracing._exporter(settings(sink="none")) is None


def test_module_level_helpers_nest_under_the_current_run(spans):
    from naip.obs import llm, tool

    def deep_helper():
        with llm("claude-sonnet-5-5", purpose="extract") as call:
            call.record_usage({"input_tokens": 10, "output_tokens": 2})

    with RunContext("job"), tool("lookup"):
        deep_helper()
    s = by_name(spans)
    assert s["extract"].parent.span_id == s["lookup"].context.span_id
    assert s["lookup"].parent.span_id == s["job"].context.span_id


def test_configure_without_logs_leaves_handlers_alone(monkeypatch):
    import logging as lg
    monkeypatch.setattr(tracing, "_settings", None)
    monkeypatch.setattr(tracing, "_provider", None)
    before = list(lg.getLogger().handlers)
    tracing.configure("x", logs=False, settings=settings(sink="none"))
    assert lg.getLogger().handlers == before
    monkeypatch.setattr(tracing, "_settings", None)


def test_events_carry_run_llm_tool_and_http_without_content(monkeypatch):
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    from naip.obs import events, tracing
    from naip.obs.settings import ObsSettings

    monkeypatch.setattr(events, "_provider", None)
    s = ObsSettings.from_env("cos-prep")
    s = s.__class__(**{**s.__dict__, "workload": "chief-of-staff", "serverless": True})
    mem = InMemoryLogRecordExporter()
    assert events.configure_events(s, exporter=mem)
    monkeypatch.setattr(tracing, "_settings", s)

    with tracing.RunContext("cos-prep", user="bryan") as run:
        with run.tool("search_work", query="SECRET PROMPT"):
            pass
        with run.llm("claude-sonnet-5-5", purpose="prep draft") as call:
            call.input("SECRET PROMPT")
            call.record_usage({"input_tokens": 1000, "output_tokens": 200})
    events.record_request("/conversations/{id}", "GET", 200, 0.05, request_id="req-1")
    events.flush()

    recs = [r.log_record if hasattr(r, "log_record") else r for r in mem.get_finished_logs()]
    by = {dict(r.attributes)["event"]: dict(r.attributes) for r in recs}
    assert set(by) == {"run", "tool", "llm", "http"}
    assert by["http"]["request_id"] == "req-1"
    llm = by["llm"]
    assert llm["workload"] == "chief-of-staff" and llm["component"] == "cos-prep"
    assert llm["model"] == "claude-sonnet-5-5" and llm["tokens_in"] == 1000 and llm["cost_usd"] > 0
    assert by["run"]["status"] == "ok" and by["run"]["name"] == "cos-prep"
    assert by["run"]["duration_s"] >= 0 and isinstance(by["run"]["ts"], float)
    assert by["http"]["route"] == "/conversations/{id}"
    assert not any("SECRET" in str(v) for a in by.values() for v in a.values())
    monkeypatch.setattr(events, "_provider", None)


def test_failed_run_event_has_error_status(monkeypatch):
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    from naip.obs import events, tracing
    from naip.obs.settings import ObsSettings

    monkeypatch.setattr(events, "_provider", None)
    mem = InMemoryLogRecordExporter()
    events.configure_events(ObsSettings.from_env("job"), exporter=mem)
    try:
        with tracing.RunContext("job"):
            raise ValueError("boom")
    except ValueError:
        pass
    events.flush()
    run = next(dict((r.log_record if hasattr(r, "log_record") else r).attributes) for r in mem.get_finished_logs())
    assert run["status"] == "error" and run["error_type"] == "ValueError"
    monkeypatch.setattr(events, "_provider", None)


def test_alert_and_kill_events_are_content_free(monkeypatch):
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    from naip.obs import events
    from naip.obs.settings import ObsSettings

    monkeypatch.setattr(events, "_provider", None)
    mem = InMemoryLogRecordExporter()
    events.configure_events(ObsSettings.from_env("invest"), exporter=mem)
    events.record_alert("disk", severity="warning", status="sent")
    events.record_kill("trip", status="tripped", by="drawdown")
    events.flush()
    recs = [dict((r.log_record if hasattr(r, "log_record") else r).attributes) for r in mem.get_finished_logs()]
    by = {r["event"]: r for r in recs}
    assert by["alert"]["name"] == "disk" and by["alert"]["severity"] == "warning"
    assert by["kill"]["name"] == "trip" and by["kill"]["by"] == "drawdown"
    assert "title" not in by["alert"] and "message" not in by["alert"]
    monkeypatch.setattr(events, "_provider", None)


def test_unrecognised_trace_sink_warns_once_and_disables_tracing(caplog):
    with caplog.at_level(logging.WARNING, logger="naip.obs"):
        assert tracing._exporter(settings(sink="langfsue")) is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "'langfsue'" in warnings[0] and "none, stdout, otlp, langfuse" in warnings[0]
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="naip.obs"):
        assert tracing._exporter(settings(sink="none")) is None
    assert not caplog.records


def test_tool_error_marks_the_tool_span_records_the_exception_and_fails_the_run(spans):
    with pytest.raises(KeyError), RunContext("job") as run, run.tool("lookup"):
        raise KeyError("missing")
    s = by_name(spans)
    tool, root = s["lookup"], s["job"]
    assert tool.status.status_code.name == "ERROR" and tool.status.description == "KeyError"
    assert tool.attributes["langfuse.observation.level"] == "ERROR"
    exc = [e for e in tool.events if e.name == "exception"]
    assert len(exc) == 1 and exc[0].attributes["exception.type"] == "KeyError"
    assert root.status.status_code.name == "ERROR" and root.status.description == "KeyError"
    assert any(e.name == "exception" for e in root.events)
    assert tool.parent.span_id == root.context.span_id


def test_sibling_spans_share_the_run_trace_and_end_after_they_start(spans):
    with RunContext("job") as run:
        with run.tool("search"):
            pass
        with run.llm("claude-sonnet-5-5", purpose="answer") as call:
            call.record_usage({"input_tokens": 10, "output_tokens": 2})
        with run.tool("save"):
            pass
    finished = spans.get_finished_spans()
    s = by_name(spans)
    assert set(s) == {"job", "search", "answer", "save"}
    assert {sp.context.trace_id for sp in finished} == {s["job"].context.trace_id}
    for name in ("search", "answer", "save"):
        assert s[name].parent.span_id == s["job"].context.span_id
    assert all(sp.end_time >= sp.start_time for sp in finished)
    assert s["search"].end_time <= s["answer"].start_time <= s["answer"].end_time <= s["save"].start_time


def test_configure_with_an_empty_environment_then_a_run_never_raises(monkeypatch):
    from naip.config import names
    from naip.obs import events

    for name in names.ALL_NAMES:
        monkeypatch.delenv(name, raising=False)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    monkeypatch.setattr(tracing, "_settings", None)
    monkeypatch.setattr(tracing, "_provider", None)
    monkeypatch.setattr(events, "_provider", None)
    try:
        s = tracing.configure()
        assert (s.sink, s.service, s.environment) == ("none", "app", "local")
        with RunContext("job", user="bryan") as run, run.tool("lookup", n=1) as t:
            t.input("text")
            with run.step("parse"), run.llm("claude-sonnet-5-5", purpose="answer") as call:
                assert call.record_usage({"input_tokens": 10, "output_tokens": 2}) > 0
        tracing.flush()
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
