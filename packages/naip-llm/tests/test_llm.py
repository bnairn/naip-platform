"""naip-llm policy tests with fake SDK clients (no network)."""

from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from naip.cost import Ledger
from naip.llm import (
    LLM,
    AnthropicBackend,
    InvalidOutput,
    ModelUnavailable,
    OpenAIBackend,
    Refused,
    TruncatedResponse,
    is_retryable,
)


class Overloaded(Exception):
    status_code = 529


class BadRequest(Exception):
    status_code = 400


class APIConnectionError(Exception):
    pass


def amsg(text="hi", stop="end_turn", model="claude-opus-5-5", parsed=None):
    return NS(content=[NS(type="text", text=text)], stop_reason=stop, model=model, parsed_output=parsed,
              usage=NS(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0,
                       cache_creation_input_tokens=0))


class FakeAnthropic:
    """Scripted: each entry is a response or an exception, consumed per call."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.messages = NS(create=self._call, parse=self._call)
        self.beta = NS(messages=NS(create=self._beta, parse=self._beta))

    def _beta(self, **kw):
        return self._call(_beta=True, **kw)

    def _call(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make(script, server_fallback=False, **kw):
    fake = FakeAnthropic(script)
    return LLM(AnthropicBackend(fake, server_fallback=server_fallback), "claude-opus-5-5", **kw), fake


def test_server_side_refusal_fallback_on_supported_models():
    llm, fake = make([amsg(), amsg(model="claude-haiku-5-5")], server_fallback=True)
    llm.call("x", prompt="p")
    c = fake.calls[0]
    assert c["_beta"] and c["fallbacks"] == "default" and c["betas"] == ["server-side-fallback-2026-07-01"]
    llm.call("x", prompt="p", model="claude-haiku-5-5")      # unsupported model: plain endpoint
    assert "_beta" not in fake.calls[1] and "fallbacks" not in fake.calls[1]


def test_plain_call_returns_text_and_cost():
    llm, fake = make([amsg("hello")])
    r = llm.call("greet", prompt="hi", effort="low")
    assert r.text == "hello" and r.tried == ["claude-opus-5-5"]
    assert fake.calls[0]["output_config"] == {"effort": "low"}
    assert fake.calls[0]["messages"] == [{"role": "user", "content": "hi"}]


def test_retryable_error_falls_back_to_next_model():
    llm, fake = make([Overloaded(), amsg("ok", model="claude-sonnet-5-5")], fallback_models=["claude-sonnet-5-5"])
    r = llm.call("x", prompt="p")
    assert r.text == "ok" and r.tried == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert [c["model"] for c in fake.calls] == ["claude-opus-5-5", "claude-sonnet-5-5"]


def test_non_retryable_error_raises_without_fallback():
    llm, fake = make([BadRequest()], fallback_models=["claude-sonnet-5-5"])
    with pytest.raises(BadRequest):
        llm.call("x", prompt="p")
    assert len(fake.calls) == 1


def test_whole_chain_unavailable():
    llm, _ = make([Overloaded(), APIConnectionError()], fallback_models=["claude-sonnet-5-5"])
    with pytest.raises(ModelUnavailable):
        llm.call("x", prompt="p")


def test_truncation_raises_and_does_not_fall_back():
    llm, fake = make([amsg("cut", stop="max_tokens")], fallback_models=["claude-sonnet-5-5"])
    with pytest.raises(TruncatedResponse):
        llm.call("x", prompt="p", max_tokens=10)
    assert len(fake.calls) == 1


def test_refusal_falls_back_then_raises_if_all_decline():
    llm, _ = make([amsg("", stop="refusal"), amsg("fine", model="claude-sonnet-5-5")],
                  fallback_models=["claude-sonnet-5-5"])
    assert llm.call("x", prompt="p").text == "fine"
    llm, _ = make([amsg("", stop="refusal")])
    with pytest.raises(Refused):
        llm.call("x", prompt="p")


class Item(BaseModel):
    name: str


def test_structured_output_retries_once_then_invalid():
    llm, fake = make([ValueError("bad json"), amsg(parsed=Item(name="a"))])
    r = llm.call("extract", prompt="p", output=Item)
    assert r.parsed == Item(name="a") and fake.calls[0]["output_format"] is Item
    llm, _ = make([ValueError("bad"), ValueError("bad again")])
    with pytest.raises(InvalidOutput):
        llm.call("extract", prompt="p", output=Item)


def test_ledger_and_budget():
    ledger = Ledger(app="t")
    llm, _ = make([amsg(), amsg()], ledger=ledger, budget=ledger.budget(daily_usd=0.01))
    llm.call("a", prompt="p")                      # $0.004 + $0.002 = $0.006
    assert ledger.spent() == pytest.approx(0.006)
    llm.call("a", prompt="p")                      # 0.006 < cap at check time
    from naip.cost import BudgetExceeded
    with pytest.raises(BudgetExceeded):
        llm.call("a", prompt="p")


class FakeOpenAI:
    def __init__(self, resp):
        self.kw = None
        self.chat = NS(completions=NS(create=self._create))
        self.resp = resp

    def _create(self, **kw):
        self.kw = kw
        return self.resp


def oresp(content, finish="stop", cost=0.0123):
    return NS(model="x-ai/grok-4.20", choices=[NS(message=NS(content=content, refusal=None), finish_reason=finish)],
              usage=NS(prompt_tokens=10, completion_tokens=5, cost=cost))


def test_openrouter_backend_uses_provider_cost_and_parses():
    fake = FakeOpenAI(oresp('{"name": "z"}'))
    ledger = Ledger()
    llm = LLM(OpenAIBackend(fake, name="openrouter"), "x-ai/grok-4.20", ledger=ledger)
    r = llm.call("extract", system="be brief", prompt="p", output=Item, effort="low")
    assert r.parsed == Item(name="z") and r.cost_usd == 0.0123
    assert ledger.spent() == pytest.approx(0.0123)
    assert fake.kw["messages"][0] == {"role": "system", "content": "be brief"}
    assert fake.kw["extra_body"] == {"usage": {"include": True}, "reasoning": {"effort": "low"}}
    assert fake.kw["response_format"]["json_schema"]["name"] == "Item"


def test_openai_backend_truncation():
    llm = LLM(OpenAIBackend(FakeOpenAI(oresp("cut", finish="length")), name="openai"), "gpt-x")
    with pytest.raises(TruncatedResponse):
        llm.call("x", prompt="p")


def test_from_env(monkeypatch):
    monkeypatch.setenv("NAIP_LLM_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("NAIP_LLM_FALLBACK_MODELS", "claude-sonnet-5, claude-haiku-5-5")
    monkeypatch.setenv("NAIP_LLM_EFFORT", "medium")
    monkeypatch.setenv("NAIP_WORKLOAD", "chief-of-staff")
    llm = LLM.from_env(client=FakeAnthropic([]))
    assert (llm.model, llm.fallback_models, llm.effort, llm.app) == (
        "claude-sonnet-5-5", ["claude-sonnet-5", "claude-haiku-5-5"], "medium", "chief-of-staff")
    monkeypatch.setenv("NAIP_LLM_BACKEND", "openrouter")
    monkeypatch.delenv("NAIP_LLM_MODEL")
    with pytest.raises(ValueError):
        LLM.from_env(client=FakeOpenAI(None))


def test_is_retryable():
    assert is_retryable(Overloaded()) and is_retryable(APIConnectionError())
    assert not is_retryable(BadRequest()) and not is_retryable(KeyError())
