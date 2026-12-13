"""Every built-in check, including the companion#133 cache_control shape. No network."""

from types import SimpleNamespace as NS

import pytest

from naip.cost import Usage, compute_cost
from naip.evals import (
    CacheControlPreserved,
    Contains,
    CustomCheck,
    EvalCase,
    HasCacheControl,
    HasCacheHit,
    LLMJudgeCheck,
    MatchesRegex,
    MaxCostUsd,
    MaxLatencyMs,
    MaxTokens,
    ModelAllowed,
    ModelForbidden,
    NoPayloadLeakage,
    NotContains,
    ToolCalled,
    ToolNotCalled,
    ValidJson,
    run_suite,
)
from naip.evals import view as view_mod
from naip.llm import Result


def case(id_, input=None, *, response=None, target=None, checks=(), tags=(), metadata=None, recorder=None):
    return run_suite([
        EvalCase(id_, checks=list(checks), input=input, target=target, response=response, tags=list(tags),
                 metadata=metadata or {}, recorder=recorder),
    ])

EPHEMERAL = {"type": "ephemeral"}
CACHED = [{"type": "text", "text": "You are Ari.", "cache_control": EPHEMERAL},
          {"type": "text", "text": "Today is Sunday."}]


def built():
    return {"system": CACHED, "messages": [{"role": "user", "content": "hi"}]}


def test_cache_control_preserved_on_structured_blocks():
    report = case("ok", built(), response=built(), checks=[HasCacheControl(), CacheControlPreserved()])
    report.assert_passed()
    assert report.cases[0].checks[0].details["blocks"] == 1


def test_flattened_system_prompt_is_the_133_regression():
    sent = {"messages": [{"role": "system", "content": "You are Ari.\nToday is Sunday."},
                         {"role": "user", "content": "hi"}]}
    report = case("133", built(), response=sent,
                  checks=[HasCacheControl(cache_type="ephemeral"), CacheControlPreserved()])
    assert not report.passed
    text = report.to_markdown()
    assert "plain string" in text
    assert "133" in text


def test_cache_control_filters_role_type_and_count():
    user = [{"type": "text", "text": "earlier", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    payload = {"system": CACHED, "messages": [{"role": "user", "content": user}]}
    assert case("s", payload, response=payload, checks=[HasCacheControl(role="system")]).passed
    assert case("u", payload, response=payload, checks=[HasCacheControl(role="user", cache_type="ephemeral")]).passed
    assert not case("miss", payload, response=payload, checks=[HasCacheControl(cache_type="persistent")]).passed
    assert not case("two", payload, response=payload, checks=[HasCacheControl(min_blocks=3)]).passed
    assert not case("none", {}, response={"messages": [{"role": "user", "content": "hi"}]},
                    checks=[HasCacheControl()]).passed


def test_cache_control_on_objects_and_ttl_must_match():
    block = NS(type="text", text="persona", cache_control=NS(type="ephemeral"))
    payload = {"system": [block]}
    assert case("ns", payload, response=payload, checks=[HasCacheControl(), CacheControlPreserved()]).passed
    sent = {"system": [{"type": "text", "text": "You are Ari.", "cache_control": {"type": "ephemeral", "ttl": "1h"}}]}
    src = {"system": [{"type": "text", "text": "You are Ari.", "cache_control": EPHEMERAL}]}
    assert not case("ttl", src, response=sent, checks=[CacheControlPreserved()]).passed


def test_cache_checks_fail_closed_without_a_request_or_source_marker():
    assert not case("no-req", "hello", response="hello", checks=[HasCacheControl()]).passed
    assert not case("no-src", {"messages": [{"role": "user", "content": "hi"}]},
                    response={"messages": [{"role": "user", "content": "hi"}]},
                    checks=[CacheControlPreserved()]).passed


def test_has_cache_hit_reads_anthropic_openai_and_usage_objects():
    assert case("hit", response={"text": "ok", "usage": {"input_tokens": 10, "cache_read_input_tokens": 50,
                                                        "output_tokens": 1}},
                checks=[HasCacheHit()]).passed
    assert not case("miss", response={"text": "ok", "usage": {"input_tokens": 10, "output_tokens": 1}},
                    checks=[HasCacheHit()]).passed
    assert not case("absent", response={"text": "ok"}, checks=[HasCacheHit()]).passed
    openai = {"text": "ok", "usage": {"prompt_tokens": 100, "completion_tokens": 5,
                                      "prompt_tokens_details": {"cached_tokens": 40}}}
    assert case("openai", response=openai, checks=[HasCacheHit(), MaxTokens(200)]).passed
    usage = Usage(input_tokens=10, output_tokens=2, cache_read_tokens=7)
    assert case("usage", response={"text": "ok", "usage": usage}, checks=[HasCacheHit()]).passed


def test_token_counts_without_naip_cost(monkeypatch):
    monkeypatch.setattr(view_mod, "_load_normalize", lambda: None)
    report = case("local", response={"text": "ok", "usage": {"prompt_tokens": 100, "completion_tokens": 5,
                                                             "prompt_tokens_details": {"cached_tokens": 40}}},
                  checks=[HasCacheHit()])
    report.assert_passed()
    assert report.cases[0].tokens.cache_read_tokens == 40
    assert report.cases[0].tokens.input_tokens == 60


def test_model_allow_and_forbid_include_the_fallback_chain():
    body = {"text": "ok", "model": "claude-haiku-4-5", "tried": ["claude-haiku-4-5"], "cost_usd": 0,
            "usage": {"input_tokens": 1, "output_tokens": 1}}
    allowed = ["claude-haiku-4-5"]
    assert case("ok", response=body, checks=[ModelAllowed(allowed), ModelForbidden(["claude-opus-5-5"])]).passed
    leaked = dict(body, fallback_models=["claude-opus-5-5"])
    assert not case("chain", response=leaked, checks=[ModelAllowed(allowed)]).passed
    assert not case("intimate", response=body, metadata={"fallback_models": ["claude-opus-5-5"]},
                    checks=[ModelForbidden(["claude-opus-5-5"])]).passed
    assert case("served-only", response=body, metadata={"fallback_models": ["claude-opus-5-5"]},
                checks=[ModelForbidden(["claude-opus-5-5"], include_fallbacks=False)]).passed
    assert not case("missing", response={"text": "ok"}, checks=[ModelAllowed(allowed)]).passed
    assert not case("banned", response=dict(body, model="claude-opus-5-5", tried=["claude-opus-5-5"]),
                    checks=[ModelForbidden(["claude-opus-5-5"])]).passed


def test_no_payload_leakage_scans_output_and_telemetry_not_the_request():
    secret = "ssn-123-45-6789"
    request = {"messages": [{"role": "user", "content": secret}]}
    clean = {"text": "the answer is 42", "request": request, "cost_usd": 0,
             "usage": {"input_tokens": 1, "output_tokens": 1}}
    assert case("clean", input={"prompt": secret}, response=clean, checks=[NoPayloadLeakage([secret])]).passed
    leaked = dict(clean, telemetry={"event": "llm", "prompt": secret})
    assert not case("telemetry", response=leaked, checks=[NoPayloadLeakage([secret])]).passed
    echoed = dict(clean, text=f"you said {secret}")
    assert not case("output", response=echoed, checks=[NoPayloadLeakage([secret])]).passed
    assert not case("ci", response=dict(clean, text="SSN-123-45-6789"),
                    checks=[NoPayloadLeakage([secret], case_sensitive=False)]).passed
    with pytest.raises(ValueError):
        NoPayloadLeakage([""])


def test_cost_tokens_and_latency_guardrails():
    usage = {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 500}
    expected = compute_cost("claude-haiku-4-5", usage)
    result = Result("hi", None, "claude-haiku-4-5", "end_turn", usage, None, "chat", ["claude-haiku-4-5"])
    assert case("priced", response=result, checks=[MaxCostUsd(expected), MaxTokens(2000)]).passed
    assert case("priced", response=result, checks=[MaxCostUsd(expected)]).cases[0].cost_usd == pytest.approx(expected)
    assert not case("over", response=result, checks=[MaxCostUsd(0)]).passed
    assert not case("nocost", response={"text": "hi", "model": "mystery-model", "usage": usage},
                    checks=[MaxCostUsd(1)]).passed
    assert case("free", response={"text": "hi", "cost_usd": 0, "usage": usage}, checks=[MaxCostUsd(0)]).passed
    assert not case("tokens", response={"text": "hi", "usage": usage, "cost_usd": 0},
                    checks=[MaxTokens(99, kind="output")]).passed
    assert case("in", response={"text": "hi", "usage": usage, "cost_usd": 0},
                checks=[MaxTokens(usage["input_tokens"] + 500, kind="input")]).passed
    with pytest.raises(ValueError):
        MaxTokens(1, kind="other")
    assert not case("slow", response={"text": "ok", "latency_ms": 250, "cost_usd": 0, "usage": usage},
                    checks=[MaxLatencyMs(100)]).passed
    assert not case("nousage", response={"text": "ok", "cost_usd": 0}, checks=[MaxTokens(10)]).passed


def test_output_assertions():
    body = {"text": "Answer: 42", "cost_usd": 0, "usage": {"input_tokens": 1, "output_tokens": 1}}
    assert case("yes", response=body, checks=[Contains("42"), NotContains("secret"), MatchesRegex(r"\d+")]).passed
    assert case("fold", response=body, checks=[Contains("answer", case_sensitive=False)]).passed
    assert not case("no", response=body, checks=[Contains("missing")]).passed
    assert not case("has", response=body, checks=[NotContains("42")]).passed
    assert not case("empty", response={"text": ""}, checks=[Contains("x")]).passed
    with pytest.raises(ValueError):
        Contains("")
    with pytest.raises(ValueError):
        MatchesRegex("(")


def test_valid_json_from_text_or_parsed_model():
    class Parsed:
        def model_dump(self):
            return {"name": "a", "n": 1}

    assert case("text", response='{"name": "a"}', checks=[ValidJson(["name"])]).passed
    assert case("parsed", response={"text": "", "parsed": Parsed()}, checks=[ValidJson(["name", "n"])]).passed
    assert not case("keys", response='{"name": "a"}', checks=[ValidJson(["name", "age"])]).passed
    assert not case("list", response="[1, 2]", checks=[ValidJson()]).passed
    assert not case("bad", response="{nope", checks=[ValidJson()]).passed
    assert not case("blank", response={"text": "  "}, checks=[ValidJson()]).passed


def test_tool_calls_anthropic_openai_and_predicates():
    anthropic = {"text": "", "response": NS(content=[NS(type="tool_use", id="t1", name="search", input={"q": "x"})])}
    assert case("a", response=anthropic, checks=[
        ToolCalled("search", arguments={"q": "x"}),
        ToolCalled("search", arguments=lambda args: args.get("q") == "x"),
        ToolNotCalled("delete"),
    ]).passed
    assert not case("args", response=anthropic, checks=[ToolCalled("search", arguments={"q": "y"})]).passed
    assert not case("missing", response=anthropic, checks=[ToolCalled("delete")]).passed
    assert not case("any", response=anthropic, checks=[ToolNotCalled()]).passed
    openai = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "function": {"name": "search", "arguments": '{"q": "x"}'}},
    ]}}]}
    assert case("oai", response=openai, checks=[ToolCalled("search", arguments={"q": "x"})]).passed
    assert case("none", response={"text": "just text"}, checks=[ToolNotCalled()]).passed


def test_custom_check_and_llm_judge_need_no_network():
    def cites(obs):
        return "pass" if "[1]" in obs.view.text else "missing citation"

    assert case("fn", response="see [1]", checks=[cites]).passed
    assert not case("custom", response="nope", checks=[CustomCheck(cites, name="cites")]).passed

    def judge(obs):
        return {"pass": "ok" in obs.view.text, "reason": "looked at the output"}

    assert case("judge", response="ok", checks=[LLMJudgeCheck("is it ok?", judge=judge)]).passed

    class FakeLLM:
        def call(self, purpose, *, prompt, **_):
            assert purpose == "eval-judge" and "rubric line" in prompt and "ship it" in prompt
            return NS(text='{"pass": true, "reason": "fine"}', parsed=None)

    report = case("llm", response="ship it", checks=[LLMJudgeCheck("rubric line", llm=FakeLLM())])
    report.assert_passed()
    with pytest.raises(ValueError):
        LLMJudgeCheck("rubric", judge=judge, llm=FakeLLM())
    with pytest.raises(ValueError):
        LLMJudgeCheck("  ")
