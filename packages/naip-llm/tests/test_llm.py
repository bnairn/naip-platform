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


def amsg(text="hi", stop="end_turn", model="claude-opus-5-5"):
    return NS(content=[NS(type="text", text=text)], stop_reason=stop, model=model,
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
    ledger = Ledger()
    llm, fake = make([amsg('{"nom": 1}'), amsg('{"name": "a"}')], ledger=ledger)
    r = llm.call("extract", prompt="p", output=Item, effort="low")
    assert r.parsed == Item(name="a")
    assert ledger.spent() == pytest.approx(0.012)          # the invalid first answer is billed too
    sent = fake.calls[0]
    assert "output_format" not in sent and sent["output_config"]["effort"] == "low"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["output_config"]["format"]["schema"]["properties"]["name"]["type"] == "string"
    llm, _ = make([amsg("not json"), amsg('{"name": 3}')])
    with pytest.raises(InvalidOutput):
        llm.call("extract", prompt="p", output=Item)


# ------------------------------------- structured output through the real anthropic SDK (#103)
# Fakes that return parsed_output=None on a cut-off hide the bug: the SDK's parse() raised there instead.
class Transport:
    """Answers /v1/messages from a script of (stop_reason, text, model) and keeps each request body."""

    def __init__(self, script):
        self.script, self.bodies, self.paths = list(script), [], []

    def __call__(self, request):
        import json

        import httpx2

        self.bodies.append(json.loads(request.content))
        self.paths.append(request.url.path)
        stop, text, model = self.script.pop(0)
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": stop, "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 100}})


def sdk_llm(script, monkeypatch, server_fallback=True, **kw):
    import anthropic
    import httpx2

    from naip import obs

    transport, spans = Transport(script), []

    class Span:
        def record_usage(self, usage, model=None, cost_usd=None):
            spans.append((model, usage.output_tokens, cost_usd))

    class SpanCM:
        def __enter__(self):
            return Span()

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(obs, "llm", lambda *a, **k: SpanCM())
    client = anthropic.Anthropic(api_key="fake-key", max_retries=0,
                                 http_client=httpx2.Client(transport=httpx2.MockTransport(transport)))
    ledger = Ledger()
    llm = LLM(AnthropicBackend(client, server_fallback=server_fallback), "claude-opus-5-5", ledger=ledger, **kw)
    return llm, transport, spans, ledger


def test_sdk_structured_cutoff_is_truncated_after_one_call(monkeypatch):
    llm, transport, spans, ledger = sdk_llm([("max_tokens", '{"name": "abc', "claude-opus-5-5")], monkeypatch,
                                            fallback_models=["claude-sonnet-5-5"])
    with pytest.raises(TruncatedResponse):
        llm.call("extract", prompt="p", output=Item, max_tokens=10)
    assert len(transport.bodies) == 1
    assert transport.bodies[0]["output_config"]["format"]["type"] == "json_schema"
    assert spans == [("claude-opus-5-5", 100, pytest.approx(0.006))]
    assert ledger.spent() == pytest.approx(0.006)


def test_sdk_structured_refusal_moves_to_next_model(monkeypatch):
    llm, transport, spans, ledger = sdk_llm(
        [("refusal", "I can't help with that.", "claude-opus-5-5"), ("end_turn", '{"name": "a"}', "claude-sonnet-5-5")],
        monkeypatch, fallback_models=["claude-sonnet-5-5"])
    r = llm.call("extract", prompt="p", output=Item)
    assert r.parsed == Item(name="a") and r.tried == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert [b["model"] for b in transport.bodies] == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert transport.paths == ["/v1/messages", "/v1/messages"] and len(spans) == 2
    assert ledger.spent() > 0.006                  # the refused call is in the ledger too
    llm, _, _, _ = sdk_llm([("refusal", "No.", "claude-opus-5-5")], monkeypatch)
    with pytest.raises(Refused):
        llm.call("extract", prompt="p", output=Item)


def test_sdk_structured_invalid_after_clean_stop_retries_once(monkeypatch):
    llm, transport, spans, ledger = sdk_llm(
        [("end_turn", '{"name": 1}', "claude-opus-5-5"), ("end_turn", "{}", "claude-opus-5-5")], monkeypatch,
        server_fallback=False, fallback_models=["claude-sonnet-5-5"])
    with pytest.raises(InvalidOutput):
        llm.call("extract", prompt="p", output=Item)
    assert len(transport.bodies) == 2 and len(spans) == 2
    assert ledger.spent() == pytest.approx(0.012)
    llm, transport, _, _ = sdk_llm([("end_turn", '{"name": "ok"}', "claude-opus-5-5")], monkeypatch)
    assert llm.call("extract", prompt="p", output=Item).parsed == Item(name="ok")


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


# ---------------------------------------------------------------- streaming
class FakeStreamCM:
    def __init__(self, deltas, final):
        self.text_stream, self.final = iter(deltas), final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.final


class FakeAnthropicStream(FakeAnthropic):
    def __init__(self, script):
        super().__init__(script)
        self.messages = NS(create=self._call, parse=self._call, stream=self._stream)

    def _stream(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def test_stream_yields_deltas_then_result():
    fake = FakeAnthropicStream([FakeStreamCM(["Hel", "lo"], amsg("Hello"))])
    llm = LLM(AnthropicBackend(fake, server_fallback=False), "claude-opus-5-5", ledger=(ledger := Ledger()))
    s = llm.stream("chat", prompt="hi")
    assert list(s) == ["Hel", "lo"]
    assert s.result.text == "Hello" and s.result.tried == ["claude-opus-5-5"]
    assert ledger.spent() == pytest.approx(0.006)


def test_stream_falls_back_before_first_token_only():
    fake = FakeAnthropicStream([Overloaded(), FakeStreamCM(["ok"], amsg("ok", model="claude-sonnet-5-5"))])
    llm = LLM(AnthropicBackend(fake, server_fallback=False), "claude-opus-5-5",
              fallback_models=["claude-sonnet-5-5"])
    s = llm.stream("chat", prompt="hi")
    assert s.text == "ok" and s.result.tried == ["claude-opus-5-5", "claude-sonnet-5-5"]

    class Broken(FakeStreamCM):
        def __init__(self):
            super().__init__([], None)

        @property
        def text_stream(self):
            yield "par"
            raise Overloaded()

        @text_stream.setter
        def text_stream(self, v):
            pass

    fake = FakeAnthropicStream([Broken()])
    llm = LLM(AnthropicBackend(fake, server_fallback=False), "claude-opus-5-5",
              fallback_models=["claude-sonnet-5-5"])
    it = iter(llm.stream("chat", prompt="hi"))
    assert next(it) == "par"
    with pytest.raises(Overloaded):        # already started: no silent switch mid-answer
        next(it)


def test_stream_truncation_optional():
    fake = FakeAnthropicStream([FakeStreamCM(["a"], amsg("a", stop="max_tokens"))] * 2)
    llm = LLM(AnthropicBackend(fake, server_fallback=False), "claude-opus-5-5")
    with pytest.raises(TruncatedResponse):
        list(llm.stream("chat", prompt="hi"))
    s = llm.stream("chat", prompt="hi", raise_on_truncation=False)
    assert s.text == "a" and s.result.stop_reason == "max_tokens"


def test_openrouter_stream_collects_usage_and_cost():
    chunks = [NS(model="x-ai/grok-4.20", usage=None, choices=[NS(delta=NS(content="Hi ", refusal=None), finish_reason=None)]),
              NS(model="x-ai/grok-4.20", usage=None, choices=[NS(delta=NS(content="there", refusal=None), finish_reason="stop")]),
              NS(model="x-ai/grok-4.20", usage=NS(prompt_tokens=5, completion_tokens=2, cost=0.001), choices=[])]
    fake = FakeOpenAI(chunks)
    s = LLM(OpenAIBackend(fake, name="openrouter"), "x-ai/grok-4.20").stream("chat", prompt="hi")
    assert list(s) == ["Hi ", "there"] and s.result.cost_usd == 0.001
    assert fake.kw["stream"] is True and fake.kw["stream_options"] == {"include_usage": True}


def test_tool_turns_pass_through():
    tool_msg = amsg("")
    tool_msg.stop_reason = "tool_use"
    tool_msg.content = [NS(type="tool_use", id="t1", name="search", input={"q": "x"})]
    llm, fake = make([tool_msg])
    r = llm.call("agent turn", prompt="find x", tools=[{"name": "search", "input_schema": {"type": "object"}}])
    assert r.stop_reason == "tool_use" and r.response.content[0].name == "search"
    assert fake.calls[0]["tools"][0]["name"] == "search"


def test_openai_no_max_tokens_and_soft_truncation():
    fake = FakeOpenAI(oresp("partial", finish="length"))
    llm = LLM(OpenAIBackend(fake, name="openrouter"), "x-ai/grok-4.20", default_max_tokens=None)
    r = llm.call("chat", prompt="p", raise_on_truncation=False)
    assert r.text == "partial" and r.stop_reason == "length" and "max_tokens" not in fake.kw


# ------------------------------------------------- prompt caching (cache_control)
EPHEMERAL = {"type": "ephemeral"}


def ostream(text="ok", cost=0.001):
    return [NS(model="anthropic/claude-haiku-4-5", usage=None,
               choices=[NS(delta=NS(content=text, refusal=None), finish_reason="stop")]),
            NS(model="anthropic/claude-haiku-4-5",
               usage=NS(prompt_tokens=1, completion_tokens=1, cost=cost), choices=[])]


def sent_messages(*, stream, name="openrouter", model="anthropic/claude-haiku-4-5", **call):
    """Messages actually handed to the OpenAI-compatible SDK (complete or stream)."""
    fake = FakeOpenAI(ostream() if stream else oresp("ok"))
    llm = LLM(OpenAIBackend(fake, name=name), model)
    if stream:
        list(llm.stream("chat", **call))
        assert fake.kw["stream"] is True
    else:
        llm.call("chat", **call)
        assert "stream" not in fake.kw
    return fake.kw["messages"]


@pytest.mark.parametrize("name", ["openrouter", "openai", "ollama"])
@pytest.mark.parametrize("stream", [False, True])
def test_cache_control_blocks_survive_openai_compatible_payload(name, stream):
    """System and user blocks keep cache_control; that is what OpenRouter forwards to Anthropic."""
    system = [
        {"type": "text", "text": "You are Ari.", "cache_control": EPHEMERAL},
        {"type": "text", "text": "Today is Sunday."},
    ]
    user = [
        {"type": "text", "text": "earlier turn", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "what should I do?"},
    ]
    msgs = sent_messages(stream=stream, name=name, system=system, messages=[{"role": "user", "content": user}])
    assert msgs[0] == {"role": "system", "content": system}
    assert msgs[1] == {"role": "user", "content": user}
    assert msgs[0]["content"][0]["cache_control"] == EPHEMERAL
    assert msgs[1]["content"][0]["cache_control"]["type"] == "ephemeral"

    # Companion puts the cached system prompt in the messages list, not only via system=.
    history = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    assert sent_messages(stream=stream, name=name, messages=history) == history


@pytest.mark.parametrize("stream", [False, True])
def test_plain_strings_and_uncached_text_blocks_still_flatten(stream):
    system = [{"type": "text", "text": "be brief"}, {"type": "text", "text": "be kind"}]
    messages = [
        {"role": "user", "content": "plain"},
        {"role": "user", "content": [{"type": "text", "text": "only text"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]},
    ]
    assert sent_messages(stream=stream, system=system, messages=messages) == [
        {"role": "system", "content": "be brief\nbe kind"},
        {"role": "user", "content": "plain"},
        {"role": "user", "content": "only text"},
        {"role": "assistant", "content": "a\nb"},
    ]


@pytest.mark.parametrize("stream", [False, True])
def test_mixed_blocks_and_multiple_cache_breakpoints_stay_structured(stream):
    mixed = [
        {"type": "text", "text": "look", "cache_control": EPHEMERAL},
        {"type": "image_url", "image_url": {"url": "https://example.invalid/a.png"}},
    ]
    breakpoints = [
        {"type": "text", "text": "prefix", "cache_control": EPHEMERAL},
        {"type": "text", "text": "middle"},
        {"type": "text", "text": "suffix", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
    ]
    # A non-dict neighbour must not be joined, and must not raise.
    odd = [{"type": "text", "text": "hi"}, "bare"]
    messages = [
        {"role": "user", "content": mixed},
        {"role": "user", "content": breakpoints},
        {"role": "user", "content": odd},
    ]
    sent = sent_messages(stream=stream, messages=messages)
    assert sent == messages
    assert [b["cache_control"] for b in sent[1]["content"] if "cache_control" in b] == [
        EPHEMERAL, {"type": "ephemeral", "ttl": "1h"}]


@pytest.mark.parametrize("stream", [False, True])
def test_empty_content_and_cached_empty_text(stream):
    cached_empty = [{"type": "text", "text": "", "cache_control": EPHEMERAL}]
    messages = [
        {"role": "user", "content": ""},
        {"role": "user", "content": []},
        {"role": "user", "content": [{"type": "text", "text": ""}]},
        {"role": "user", "content": None},
        {"role": "user", "content": cached_empty},
    ]
    assert sent_messages(stream=stream, messages=messages) == [
        {"role": "user", "content": ""},
        {"role": "user", "content": ""},          # empty text-only list still joins to ""
        {"role": "user", "content": ""},
        {"role": "user", "content": None},
        {"role": "user", "content": cached_empty},
    ]
    # Falsy system is omitted entirely (unchanged); an empty cached block is not.
    assert sent_messages(stream=stream, system="", messages=[{"role": "user", "content": "hi"}]) == [
        {"role": "user", "content": "hi"}]
    assert sent_messages(stream=stream, system=[], messages=[{"role": "user", "content": "hi"}]) == [
        {"role": "user", "content": "hi"}]


@pytest.mark.parametrize("stream", [False, True])
def test_anthropic_backend_passes_cache_control_through(stream):
    system = [{"type": "text", "text": "sys", "cache_control": EPHEMERAL}]
    messages = [{"role": "user", "content": [
        {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "there"},
    ]}]
    if stream:
        fake = FakeAnthropicStream([FakeStreamCM(["ok"], amsg("ok"))])
        llm = LLM(AnthropicBackend(fake, server_fallback=False), "claude-opus-5-5")
        assert list(llm.stream("chat", system=system, messages=messages)) == ["ok"]
    else:
        llm, fake = make([amsg("ok")])
        llm.call("chat", system=system, messages=messages)
    assert fake.calls[0]["system"] == system
    assert fake.calls[0]["messages"] == messages
    assert fake.calls[0]["system"][0]["cache_control"] == EPHEMERAL
    assert fake.calls[0]["messages"][0]["content"][0]["cache_control"]["type"] == "ephemeral"


def test_raw_prices_from_tokens_when_provider_reports_no_charge():
    from types import SimpleNamespace

    from naip.llm.backends import Raw

    usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=0, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    from naip.cost import pricing

    price = pricing.price_for("claude-opus-5-5")
    r = Raw("x", None, "ok", "end_turn", usage, "claude-opus-5-5")
    # 1M input tokens cost exactly the table's per-million input rate.
    assert r.cost_usd == pytest.approx(price.input) and r.extra["cost_source"] == "price_table"
    assert Raw("x", None, "ok", "stop", usage, "claude-opus-5-5", cost_usd=0.5).cost_usd == 0.5
    assert Raw("x", None, "ok", "stop", usage, "llama3:8b").cost_usd is None


def test_anthropic_call_result_carries_table_cost():
    from naip.cost import pricing

    price = pricing.price_for("claude-opus-5-5")
    llm, _ = make([amsg()])           # usage: 1000 input, 100 output, no cache
    r = llm.call("x", prompt="p")
    assert r.cost_usd == pytest.approx((1000 * price.input + 100 * price.output) / 1_000_000)
