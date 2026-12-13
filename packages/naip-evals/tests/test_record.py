"""Offline recording: prompt builders, naip.llm backends, and the SDK payload cache_control rides on."""

from types import SimpleNamespace as NS

import pytest

from naip.evals import (
    CacheControlPreserved,
    CapturedCall,
    Contains,
    EvalCase,
    HasCacheControl,
    HasCacheHit,
    MaxCostUsd,
    ModelAllowed,
    ModelForbidden,
    Recording,
    RecordingBackend,
    RecordingClient,
    ToolCalled,
    run_suite,
)
from naip.llm import LLM, AnthropicBackend, OpenAIBackend

EPHEMERAL = {"type": "ephemeral"}


def cached_payload():
    system = [
        {"type": "text", "text": "You are Ari.", "cache_control": EPHEMERAL},
        {"type": "text", "text": "Today is Sunday."},
    ]
    return {"system": system, "messages": [{"role": "user", "content": "hi"}]}


class Overloaded(Exception):
    status_code = 529


def test_recording_wraps_a_prompt_builder_and_keeps_exceptions():
    rec = Recording()

    def build(payload):
        return {"system": payload["system"], "messages": payload["messages"], "model": "claude-haiku-4-5"}

    wrapped = rec.wrap(build)
    sent = wrapped(cached_payload())
    assert rec.calls[0].request["system"][0]["cache_control"] == EPHEMERAL
    report = run_suite([
        EvalCase("built", input=cached_payload(), response=sent,
                 checks=[HasCacheControl(cache_type="ephemeral", role="system"), CacheControlPreserved()]),
    ])
    report.assert_passed()

    def boom(_payload):
        raise ValueError("nope")

    with pytest.raises(ValueError):
        rec.wrap(boom)(cached_payload())
    assert rec.calls[-1].error.startswith("ValueError")


def test_recording_backend_is_a_naip_llm_backend_with_no_spend():
    usage = {"input_tokens": 20, "output_tokens": 4, "cache_read_input_tokens": 100}
    backend = RecordingBackend(script=[
        Overloaded(),
        {"text": "ok", "usage": usage, "cost_usd": 0.001, "tool_calls": [{"name": "search", "arguments": {"q": "x"}}]},
    ])
    llm = LLM(backend, "claude-haiku-4-5", fallback_models=["claude-sonnet-5-5"])
    payload = cached_payload()

    def send(body):
        return llm.call("chat", system=body["system"], messages=body["messages"],
                        tools=[{"name": "search", "input_schema": {"type": "object"}}])

    report = run_suite([
        EvalCase("turn", input=payload, target=send, recorder=backend,
                 checks=[Contains("ok"), HasCacheHit(), MaxCostUsd(0.01), ToolCalled("search", arguments={"q": "x"}),
                         HasCacheControl(role="system"),
                         ModelAllowed(["claude-haiku-4-5", "claude-sonnet-5-5"]),
                         ModelForbidden(["claude-opus-5-5"])]),
    ])
    report.assert_passed()
    result = report.cases[0]
    assert result.tokens.cache_read_tokens == 100
    # The backend records the request naip-llm handed it, before a provider client could flatten it.
    assert backend.calls[-1].request["system"][0]["cache_control"] == EPHEMERAL
    assert backend.calls[0].error.startswith("Overloaded")


def test_openai_sdk_payload_keeps_cache_control_blocks():
    """Locks the companion#133 contract: the bytes we would send still carry cache_control."""
    client = RecordingClient(text="ok", cost_usd=0.0)
    llm = LLM(OpenAIBackend(client, name="openrouter"), "anthropic/claude-haiku-4-5")
    payload = cached_payload()

    def send(body):
        return llm.call("chat", system=body["system"], messages=body["messages"])

    report = run_suite([
        EvalCase("companion-133", input=payload, target=send, recorder=client, tags=["cache"],
                 checks=[HasCacheControl(cache_type="ephemeral", role="system"), CacheControlPreserved()]),
    ])
    report.assert_passed()
    sent = client.calls[0].request["messages"]
    assert sent[0]["role"] == "system"
    assert sent[0]["content"][0]["cache_control"] == EPHEMERAL
    assert isinstance(sent[0]["content"], list)


def test_anthropic_sdk_payload_and_stream_are_recorded():
    client = RecordingClient(text="Hello", cost_usd=0.0,
                             usage={"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 3})
    llm = LLM(AnthropicBackend(client, server_fallback=False), "claude-haiku-4-5")
    payload = cached_payload()
    report = run_suite([
        EvalCase("anthropic", input=payload, recorder=client,
                 target=lambda body: llm.call("chat", system=body["system"], messages=body["messages"]),
                 checks=[HasCacheControl(), CacheControlPreserved(), HasCacheHit(), Contains("Hello")]),
    ])
    report.assert_passed()
    assert client.calls[0].request["system"][0]["cache_control"] == EPHEMERAL

    streamed = RecordingClient(text="Hello")
    live = LLM(OpenAIBackend(streamed, name="openai"), "gpt-x")
    assert live.stream("chat", prompt="hi").text == "Hello"
    assert streamed.calls[0].request["messages"][0]["content"] == "hi"


def test_captured_call_can_be_the_recorded_response():
    call = CapturedCall(
        request={"model": "claude-haiku-4-5", "messages": [
            {"role": "system", "content": [{"type": "text", "text": "sys", "cache_control": EPHEMERAL}]},
        ]},
        text="ok", model="claude-haiku-4-5", cost_usd=0.0,
        usage=NS(input_tokens=4, output_tokens=1, cache_read_input_tokens=2),
        tried=["claude-haiku-4-5"],
    )
    report = run_suite([
        EvalCase("rec", response=call, checks=[Contains("ok"), HasCacheHit(), HasCacheControl(), MaxCostUsd(0.01),
                                               ModelAllowed(["claude-haiku-4-5"])]),
    ])
    report.assert_passed()
