"""naip-embeddings Embedder: batching, truncation, isolation, cache, cost, events, privacy. Fakes only, no network."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import types

import pytest

from naip.cost import BudgetExceeded, Ledger, compute_cost
from naip.embeddings import Embedder, EmbeddingError, EmbedUsage, ProviderError, truncate
from naip.embeddings import _truncate as tr
from naip.embeddings.cache import MemoryCache, NoCache, cache_key
from naip.embeddings.providers import FakeProvider, FakeProviderError, ProviderResponse
from naip.obs import tracing
from naip.obs.settings import ObsSettings

MODEL = "text-embedding-3-small"   # priced in naip-cost


def make(provider=None, **kw):
    provider = provider or FakeProvider()
    return provider, Embedder(provider, kw.pop("model", MODEL), **kw)


def sent(provider):
    return [r["texts"] for r in provider.requests]


# ---------------------------------------------------------------- batching and order

def test_150_texts_in_batches_of_64_keep_input_order():
    p, emb = make(batch_size=64)
    texts = [f"text number {i}" for i in range(150)]
    res = emb.embed(texts)
    assert [len(b) for b in sent(p)] == [64, 64, 22]
    assert [t for b in sent(p) for t in b] == texts
    assert len(res.vectors) == 150
    assert res.vectors == [p.vector(t, MODEL) for t in texts]
    assert res.cache_hits == 0


def test_a_batch_over_the_token_limit_is_split_under_batch_size():
    p, emb = make(FakeProvider(max_batch_tokens=10), batch_size=64)
    texts = [f"w{i} x y z" for i in range(5)]   # 8 characters: estimated at 3 tokens each
    res = emb.embed(texts)
    assert all(v is not None for v in res.vectors)
    assert [len(b) for b in sent(p)] == [3, 2]
    assert [t for b in sent(p) for t in b] == texts


def test_batch_size_is_capped_at_the_provider_limit():
    _, emb = make(FakeProvider(max_batch_inputs=10), batch_size=64)
    assert emb.batch_size == 10


def test_duplicate_texts_are_sent_once_and_fill_every_position():
    p, emb = make()
    res = emb.embed(["same", "other", "same"])
    assert sent(p) == [["same", "other"]]
    assert res.vectors[0] == res.vectors[2] == p.vector("same", MODEL)


def test_a_single_string_is_rejected():
    _, emb = make()
    with pytest.raises(TypeError):
        emb.embed("not a list")


# ---------------------------------------------------------------- truncation

class FakeEncoding:
    """One token per word. Like tiktoken, a special-token string raises unless ``disallowed_special=()``."""

    def encode(self, text, *, allowed_special=frozenset(), disallowed_special="all"):
        if disallowed_special == "all" and "<|endoftext|>" in text:
            raise ValueError("Encountered text corresponding to disallowed special token '<|endoftext|>'.")
        return text.split()

    def decode(self, tokens):
        return " ".join(tokens)


def fake_tiktoken(monkeypatch, *, fail: bool = False):
    mod = types.ModuleType("tiktoken")
    calls = []

    def encoding_for_model(model):
        calls.append(model)
        if fail:
            raise OSError("no network to fetch the vocabulary")
        return FakeEncoding()

    mod.encoding_for_model = encoding_for_model
    mod.get_encoding = lambda name: FakeEncoding()
    monkeypatch.setitem(sys.modules, "tiktoken", mod)
    return calls


def test_truncation_is_exact_with_tiktoken(monkeypatch):
    calls = fake_tiktoken(monkeypatch)
    p, emb = make(max_tokens=3)
    emb.embed(["one two three four five", "short"])
    assert sent(p) == [["one two three", "short"]]
    assert truncate("a b c d", MODEL, 2) == "a b"
    assert calls == [MODEL]   # the encoding is loaded once and reused


def test_special_token_text_is_embedded_as_ordinary_text(monkeypatch):
    # The API tokenizes "<|endoftext|>" as plain text; tiktoken's default would raise before any request.
    fake_tiktoken(monkeypatch)
    p, emb = make()
    text = "a note about <|endoftext|> in prompts"
    res = emb.embed([text, "plain"])
    assert sent(p) == [[text, "plain"]]
    assert res.vectors[0] == p.vector(text, MODEL)


def test_unknown_openai_model_uses_the_base_encoding(monkeypatch):
    mod = types.ModuleType("tiktoken")

    def encoding_for_model(model):
        raise KeyError(model)

    mod.encoding_for_model = encoding_for_model
    mod.get_encoding = lambda name: FakeEncoding()
    monkeypatch.setitem(sys.modules, "tiktoken", mod)
    assert truncate("a b c d", "text-embedding-9", 2) == "a b"


def test_truncation_falls_back_to_a_character_ceiling_and_warns_once(monkeypatch, caplog):
    fake_tiktoken(monkeypatch, fail=True)
    p, emb = make(max_tokens=2)
    with caplog.at_level(logging.WARNING, logger="naip.embeddings"):
        emb.embed(["abcdefghij"])
        emb.embed(["klmnopqrst"])
        assert truncate("zyxwvutsrq", "text-embedding-3-large", 2) == "zyxwvu"
    assert sent(p) == [["abcdef"], ["klmnop"]]   # 2 tokens x 3 characters
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "OSError" in warnings[0].getMessage()


def test_missing_tiktoken_falls_back_too(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "tiktoken", None)
    with caplog.at_level(logging.WARNING, logger="naip.embeddings"):
        assert truncate("abcdefghij", MODEL, 1) == "abc"
    assert "not installed" in caplog.records[0].getMessage()


def test_non_openai_models_use_the_ceiling_without_a_warning(caplog):
    with caplog.at_level(logging.WARNING, logger="naip.embeddings"):
        assert truncate("x" * 100, "voyage-3.5", 10) == "x" * 30
        assert truncate("short", "voyage-3.5") == "short"
    assert caplog.records == []


def test_default_max_tokens_follow_the_model():
    assert make(model="voyage-3.5")[1].max_tokens == 31000
    assert make()[1].max_tokens == 8000
    assert make(model="something-else")[1].max_tokens == tr.DEFAULT_MAX_TOKENS


def test_empty_and_whitespace_input_is_sent_as_a_space():
    p, emb = make()
    res = emb.embed(["", "   ", "\n\t", "real"])
    assert sent(p) == [[" ", "real"]]
    assert res.vectors[0] == res.vectors[1] == res.vectors[2] == p.vector(" ", MODEL)


# ---------------------------------------------------------------- failure isolation

def test_skip_failures_retries_one_at_a_time_and_leaves_none(caplog):
    texts = [f"t{i}" for i in range(6)]
    p, emb = make(FakeProvider(fail_on={"t3"}))
    with caplog.at_level(logging.WARNING, logger="naip.embeddings"):
        res = emb.embed(texts, skip_failures=True)
    assert sent(p) == [texts] + [[t] for t in texts]
    assert res.vectors[3] is None
    assert all(res.vectors[i] == p.vector(t, MODEL) for i, t in enumerate(texts) if i != 3)
    assert any("position 3" in r.getMessage() and "FakeProviderError" in r.getMessage() for r in caplog.records)


def test_by_default_a_provider_error_is_raised():
    _, emb = make(FakeProvider(fail_on={"t3"}), batch_size=2)
    with pytest.raises(ProviderError) as info:
        emb.embed([f"t{i}" for i in range(6)])
    err = info.value
    assert isinstance(err.original, FakeProviderError) and err.error_type == "FakeProviderError"
    assert err.position == 2 and err.status_code is None
    assert err.__cause__ is None and err.__suppress_context__
    with pytest.raises(ProviderError):
        emb.embed_query("t3")


def test_provider_error_carries_the_http_status():
    class RateLimited(Exception):
        status_code = 429

    class Limited(FakeProvider):
        def embed(self, texts, model, *, dimensions, input_type):
            raise RateLimited("slow down")

    with pytest.raises(ProviderError) as info:
        make(Limited())[1].embed(["a"])
    assert info.value.status_code == 429 and info.value.error_type == "RateLimited"


def test_failed_inputs_are_not_cached_and_are_retried_next_time():
    p, emb = make(FakeProvider(fail_on={"t1"}))
    emb.embed(["t0", "t1", "t2"], skip_failures=True)
    p.fail_on = set()
    p.requests.clear()
    res = emb.embed(["t0", "t1", "t2"], skip_failures=True)
    assert sent(p) == [["t1"]]
    assert res.cache_hits == 2 and all(v is not None for v in res.vectors)


def test_fewer_vectors_than_inputs_raises_even_with_skip_failures():
    _, emb = make(FakeProvider(drop_vectors=1))
    with pytest.raises(EmbeddingError, match="1 vectors for 2 inputs"):
        emb.embed(["a", "b"], skip_failures=True)


# ---------------------------------------------------------------- cache

def test_a_second_call_is_served_from_the_cache_at_no_cost():
    p, emb = make()
    texts = ["alpha", "beta", "gamma"]
    first = emb.embed(texts)
    assert first.cost_usd is not None and first.cost_usd > 0
    second = emb.embed(texts)
    assert len(p.requests) == 1
    assert second.cache_hits == 3 and second.cost_usd == 0 and second.input_tokens == 0
    assert second.vectors == first.vectors


def test_cached_vectors_are_copies():
    _, emb = make()
    emb.embed(["alpha"]).vectors[0].append(99.0)
    assert len(emb.embed(["alpha"]).vectors[0]) == 8


@pytest.mark.parametrize("change", [{"model": "text-embedding-3-large"}, {"dimensions": 4}])
def test_model_and_dimensions_are_in_the_key(change):
    cache = MemoryCache()
    p = FakeProvider()
    Embedder(p, MODEL, cache=cache).embed(["alpha"])
    Embedder(p, change.pop("model", MODEL), cache=cache, **change).embed(["alpha"])
    assert len(p.requests) == 2


def test_input_type_is_keyed_only_when_the_provider_uses_it():
    p, emb = make(FakeProvider(uses_input_type=True))
    emb.embed(["chunk"], input_type="document")
    emb.embed_query("chunk")
    assert [r["input_type"] for r in p.requests] == ["document", "query"]
    assert p.vector("chunk", MODEL, None, "query") != p.vector("chunk", MODEL, None, "document")

    p, emb = make(FakeProvider(uses_input_type=False))
    emb.embed(["chunk"], input_type="document")
    assert emb.embed_query("chunk") == p.vector("chunk", MODEL)
    assert len(p.requests) == 1


def test_no_cache_always_sends():
    p, emb = make(cache=NoCache())
    emb.embed(["a"])
    emb.embed(["a"])
    assert len(p.requests) == 2


def test_cache_key_is_the_sha256_of_the_json_field_list():
    fields = ["openai", MODEL, 256, None, "hello"]
    assert cache_key(*fields) == hashlib.sha256(json.dumps(fields).encode()).hexdigest()
    # Plain concatenation would make these equal ("a"+"bc" == "ab"+"c").
    assert cache_key("openai", "a", None, None, "bc") != cache_key("openai", "ab", None, None, "c")


def test_the_cache_stores_the_sent_text_key_and_never_the_text():
    cache = MemoryCache()
    _, emb = make(cache=cache)
    emb.embed(["secret words"])
    key = cache_key("fake", MODEL, None, None, "secret words")
    assert list(cache._data) == [key]
    assert "secret" not in repr(cache._data)


# ---------------------------------------------------------------- cost, events, privacy

def test_each_request_emits_one_llm_event_with_cost(llm_events):
    p, emb = make(batch_size=2, purpose="backfill")
    res = emb.embed(["one two", "three", "four five six"])
    evs = llm_events()
    assert len(evs) == len(p.requests) == 2
    assert [e["tokens_in"] for e in evs] == [3, 3]
    for e in evs:
        assert e["purpose"] == "backfill" and e["model"] == MODEL and e["tokens_out"] == 0
        assert e["status"] == "ok"
        assert e["cost_usd"] == pytest.approx(compute_cost(MODEL, input_tokens=3))
    assert res.input_tokens == 6
    assert res.cost_usd == pytest.approx(compute_cost(MODEL, input_tokens=6))
    emb.embed(["one two"])
    assert len(llm_events()) == 2   # a cache hit sends nothing and emits nothing


def test_unpriced_model_has_no_cost(llm_events):
    _, emb = make(model="unpriced-embedding-model")   # not voyage-3.5: naip-cost prices Voyage since #84
    res = emb.embed(["hello"])
    assert res.cost_usd is None and res.input_tokens == 1
    assert "cost_usd" not in llm_events()[0]


class EchoingProvider(FakeProvider):
    """Fails the way real APIs can: the error message echoes the input."""

    def embed(self, texts, model, *, dimensions, input_type):
        self.requests.append({"texts": list(texts)})
        if any("SENTINEL" in t for t in texts):
            raise ValueError(f"invalid input: {texts!r}")
        return super().embed(texts, model, dimensions=dimensions, input_type=input_type)


def test_no_span_event_or_log_contains_input_text_even_with_payload_capture(monkeypatch, spans, llm_events, caplog):
    monkeypatch.setenv("NAIP_CAPTURE_PAYLOADS", "true")
    s = ObsSettings.from_env("embed-test")
    assert s.capture_payloads
    monkeypatch.setattr(tracing, "_settings", s.__class__(**{**s.__dict__, "serverless": False}))
    # Built at runtime so the test's own source lines (which tracebacks quote) don't contain the sentinel.
    tag = "SENTI" + "NEL"
    first = ["fine " + "text", f"{tag} private note", "more fine " + "text"]
    second = [f"{tag} again"]
    _, emb = make(EchoingProvider(), batch_size=2)
    with caplog.at_level(logging.DEBUG):
        with tracing.RunContext("job"):
            res = emb.embed(first, skip_failures=True)
        with pytest.raises(ProviderError), tracing.RunContext("job2"):
            emb.embed(second)
    assert res.vectors[1] is None and res.vectors[0] is not None

    dump = []
    for s in spans.get_finished_spans():
        dump.append(repr(dict(s.attributes)))
        dump.extend(repr(dict(ev.attributes)) for ev in s.events)
    dump.extend(repr(e) for e in llm_events())
    dump.extend(r.getMessage() + repr(r.args) for r in caplog.records)
    blob = "\n".join(dump)
    assert "SENTINEL" not in blob and "fine text" not in blob
    errors = [e for e in llm_events() if e["status"] == "error"]
    assert errors and all(e["error_type"] == "ValueError" for e in errors)
    assert any("position 1" in r.getMessage() for r in caplog.records)


def test_budget_over_its_cap_raises_before_any_request():
    ledger = Ledger()
    ledger.record(MODEL, {"input_tokens": 1}, cost_usd=5.0)
    p, emb = make(budget=ledger.budget(daily_usd=1.0))
    with pytest.raises(BudgetExceeded):
        emb.embed(["a"])
    assert p.requests == []


def test_ledger_gets_one_entry_per_request():
    ledger = Ledger()
    p, emb = make(batch_size=2, ledger=ledger, purpose="search")
    emb.embed(["a", "b", "c"])
    entries = ledger.entries()
    assert len(entries) == 2 == len(p.requests)
    assert {e.feature for e in entries} == {"search"} and entries[0].input_tokens == 2


def test_a_broken_ledger_or_hook_does_not_break_the_call(caplog):
    class Broken:
        def record(self, *a, **k):
            raise RuntimeError("disk full")

    def hook(usage):
        raise RuntimeError("tracker down")

    _, emb = make(ledger=Broken(), on_usage=hook)
    assert emb.embed(["a"]).vectors[0] is not None


def test_on_usage_is_called_once_per_request_with_counts():
    seen: list[EmbedUsage] = []
    _, emb = make(batch_size=2, on_usage=seen.append)
    emb.embed(["a b", "c", "d e f"])
    emb.embed(["a b"])   # cache hit: no call
    assert [(u.provider, u.model, u.inputs, u.input_tokens) for u in seen] == [
        ("fake", MODEL, 2, 3), ("fake", MODEL, 1, 3)]
    assert seen[0].cost_usd == pytest.approx(compute_cost(MODEL, input_tokens=3))


def test_embed_query_returns_one_vector():
    p, emb = make()
    assert emb.embed_query("q") == p.vector("q", MODEL)
    assert p.requests[0]["input_type"] == "query"


def test_repr_has_no_secrets():
    _, emb = make()
    assert "fake" in repr(emb)


def test_model_is_required():
    with pytest.raises(ValueError):
        Embedder(FakeProvider(), "")


def test_provider_response_shape():
    assert ProviderResponse([[1.0]], 3).input_tokens == 3
