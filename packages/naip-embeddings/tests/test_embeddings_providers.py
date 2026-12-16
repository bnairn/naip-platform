"""naip-embeddings providers, caches and from_env(). Fake SDK modules, no network, no keys."""

from __future__ import annotations

import gc
import sqlite3
import sys
import tracemalloc
import types
from types import SimpleNamespace
from typing import ClassVar

import pytest

from naip.config import ConfigError
from naip.embeddings import Embedder
from naip.embeddings.cache import DEFAULT_MAX_BYTES, MemoryCache, NoCache, SqliteCache, from_spec
from naip.embeddings.providers import FakeProvider, OpenAIProvider, Provider, VoyageProvider, openai_cache_id

MODEL = "text-embedding-3-small"


# ---------------------------------------------------------------- fake SDKs

class FakeOpenAI:
    instances: ClassVar[list[FakeOpenAI]] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.calls: list[dict] = []
        self.embeddings = SimpleNamespace(create=self._create)
        FakeOpenAI.instances.append(self)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        n = len(kwargs["input"])
        # Out of order on purpose: the provider must sort by index.
        data = [SimpleNamespace(index=i, embedding=[float(i), 0.5]) for i in reversed(range(n))]
        return SimpleNamespace(data=data, usage=SimpleNamespace(prompt_tokens=7 * n, total_tokens=7 * n))


@pytest.fixture()
def fake_openai(monkeypatch):
    FakeOpenAI.instances = []
    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=FakeOpenAI))
    return FakeOpenAI


class FakeVoyage:
    instances: ClassVar[list[FakeVoyage]] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.calls: list[tuple] = []
        FakeVoyage.instances.append(self)

    def embed(self, texts, **kwargs):
        self.calls.append((list(texts), kwargs))
        return SimpleNamespace(embeddings=[[1.0, 2.0] for _ in texts], total_tokens=3 * len(texts))


@pytest.fixture()
def fake_voyage(monkeypatch):
    FakeVoyage.instances = []
    monkeypatch.setitem(sys.modules, "voyageai", types.SimpleNamespace(Client=FakeVoyage))
    return FakeVoyage


# ---------------------------------------------------------------- OpenAI

def test_openai_provider_passes_settings_and_maps_usage(fake_openai):
    p = OpenAIProvider(api_key="fake-key", base_url="http://llm.example.internal:8080/v1", max_retries=5, timeout=9)
    assert isinstance(p, Provider)
    resp = p.embed(["a", "b"], MODEL, dimensions=256, input_type="query")
    client = fake_openai.instances[0]
    assert client.kwargs == {"api_key": "fake-key", "base_url": "http://llm.example.internal:8080/v1",
                             "max_retries": 5, "timeout": 9}
    assert client.calls == [{"model": MODEL, "input": ["a", "b"], "dimensions": 256}]   # no input_type sent
    assert resp.vectors == [[0.0, 0.5], [1.0, 0.5]] and resp.input_tokens == 14
    p.embed(["c"], MODEL, dimensions=None, input_type=None)
    assert "dimensions" not in client.calls[1] and len(fake_openai.instances) == 1   # one client, reused


def test_openai_provider_uses_a_given_client():
    client = FakeOpenAI()
    p = OpenAIProvider(client=client)
    p.embed(["x"], MODEL, dimensions=None, input_type=None)
    assert client.calls and "fake-key" not in repr(OpenAIProvider(api_key="fake-key"))


def test_openai_cache_ids():
    assert openai_cache_id(None) == "openai"
    assert openai_cache_id("https://api.openai.com/v1") == "openai"
    assert openai_cache_id("https://LLM.example.internal/v1") == "openai:llm.example.internal"
    assert openai_cache_id("http://localhost:11434/v1") == "openai:localhost:11434"
    assert openai_cache_id("llm.example.internal") == "openai:llm.example.internal"
    assert VoyageProvider().cache_id == "voyage"


def test_a_different_endpoint_misses_the_cache(fake_openai):
    cache = MemoryCache()
    for base in ("https://a.example/v1", "https://b.example/v1", "https://a.example/v1"):
        Embedder(OpenAIProvider(base_url=base), MODEL, cache=cache).embed(["same text"])
    assert sum(len(c.calls) for c in fake_openai.instances) == 2


# ---------------------------------------------------------------- Voyage

def test_voyage_provider_maps_input_type_and_dimensions(fake_voyage):
    p = VoyageProvider(api_key="fake-key", max_retries=4, timeout=30)
    assert p.uses_input_type and p.max_batch_inputs == 1000
    resp = p.embed(["a", "b"], "voyage-3.5", dimensions=512, input_type="document")
    client = fake_voyage.instances[0]
    assert client.kwargs == {"api_key": "fake-key", "max_retries": 4, "timeout": 30}
    assert client.calls == [(["a", "b"], {"model": "voyage-3.5", "input_type": "document", "output_dimension": 512})]
    assert resp.input_tokens == 6 and resp.vectors == [[1.0, 2.0], [1.0, 2.0]]
    p.embed(["q"], "voyage-3.5", dimensions=None, input_type="query")
    assert client.calls[1][1] == {"model": "voyage-3.5", "input_type": "query"}


def test_embed_query_through_voyage_sends_query(fake_voyage):
    emb = Embedder(VoyageProvider(), "voyage-3.5")
    emb.embed(["chunk"], input_type="document")
    emb.embed_query("chunk")
    assert [c[1]["input_type"] for c in fake_voyage.instances[0].calls] == ["document", "query"]


# ---------------------------------------------------------------- caches

def test_sqlite_cache_survives_a_reopen_and_stores_no_text(tmp_path):
    path = tmp_path / "sub" / "emb.sqlite"
    p = FakeProvider()
    with SqliteCache(path) as cache:
        first = Embedder(p, MODEL, cache=cache).embed(["private words", "more"]).vectors
    with SqliteCache(path) as cache:
        res = Embedder(p, MODEL, cache=cache).embed(["private words", "more"])
    assert len(p.requests) == 1 and res.cache_hits == 2 and res.vectors == first
    con = sqlite3.connect(path)
    cols = [row[1] for row in con.execute("PRAGMA table_info(embeddings)")]
    rows = con.execute("SELECT key, vector FROM embeddings").fetchall()
    con.close()
    assert cols == ["key", "vector"]
    assert b"private" not in b"".join(r[1] for r in rows) and all("private" not in r[0] for r in rows)


def test_sqlite_cache_reads_many_keys_in_chunks(tmp_path):
    cache = SqliteCache(tmp_path / "c.sqlite")
    items = {f"k{i}": [float(i)] for i in range(1200)}
    cache.put_many(items)
    cache.put_many({})
    assert cache.get_many(list(items) + ["missing"]) == items
    cache.close()


def test_memory_cache_evicts_the_least_recently_used():
    cache = MemoryCache(maxsize=2)
    cache.put_many({"a": [1.0], "b": [2.0]})
    cache.get_many(["a"])
    cache.put_many({"c": [3.0]})
    assert set(cache.get_many(["a", "b", "c"])) == {"a", "c"} and len(cache) == 2
    with pytest.raises(ValueError):
        MemoryCache(maxsize=0)
    with pytest.raises(ValueError):
        MemoryCache(max_bytes=0)


def test_memory_cache_evicts_by_bytes_and_keeps_its_count_right():
    probe = MemoryCache()
    probe.put_many({"a": [0.5] * 100})
    entry = probe.nbytes
    cache = MemoryCache(max_bytes=entry * 2)
    cache.put_many({"a": [0.5] * 100, "b": [1.5] * 100})
    cache.get_many(["a"])
    cache.put_many({"c": [2.5] * 100})
    assert set(cache.get_many(["a", "b", "c"])) == {"a", "c"} and cache.nbytes == entry * 2
    cache.put_many({"a": [3.5] * 100})            # replacing a key doesn't count it twice
    assert len(cache) == 2 and cache.nbytes == entry * 2 and cache.get_many(["a"])["a"] == [3.5] * 100
    cache.put_many({"big": [0.0] * 1000})         # bigger than the bound on its own: not kept
    assert len(cache) == 0 and cache.nbytes == 0
    unbounded = MemoryCache(maxsize=3, max_bytes=None)
    unbounded.put_many({str(i): [0.0] * 5000 for i in range(4)})
    assert len(unbounded) == 3


def test_memory_cache_returns_exact_floats_as_lists():
    cache = MemoryCache()
    vec = [0.1, -2.5e-300, 1 / 3, 7.0]
    cache.put_many({"k": vec})
    got = cache.get_many(["k"])["k"]
    assert type(got) is list and got == vec


def test_default_embedder_cache_stays_under_its_documented_bound():
    """Issue #94: in 0.1.0 a full default cache of 1536-dim vectors took about 490 MB."""
    cache = Embedder(FakeProvider(), MODEL).cache
    assert isinstance(cache, MemoryCache) and cache.max_bytes == DEFAULT_MAX_BYTES == 32 * 1024 * 1024
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        for start in range(0, 10_000, 500):           # the full default maxsize, 500 vectors at a time
            cache.put_many({f"{i:064x}": [i / 7.0] * 1536 for i in range(start, start + 500)})
        gc.collect()
        held = tracemalloc.get_traced_memory()[0] - base
    finally:
        tracemalloc.stop()
    assert cache.nbytes <= DEFAULT_MAX_BYTES
    assert 2_400 <= len(cache) <= 2_800           # the documented "about 2,600"
    assert held <= DEFAULT_MAX_BYTES, f"{held / 2**20:.1f} MiB held"


def test_cache_specs(tmp_path):
    assert isinstance(from_spec("memory"), MemoryCache)
    assert isinstance(from_spec(" NONE "), NoCache)
    sq = from_spec(f"sqlite:{tmp_path / 'x.sqlite'}")
    assert isinstance(sq, SqliteCache)
    sq.close()
    for bad in ("redis://x", "sqlite:", "sqlite:  "):
        with pytest.raises(ValueError, match="NAIP_EMBED_CACHE"):
            from_spec(bad)


# ---------------------------------------------------------------- from_env

EMBED_VARS = ("NAIP_EMBED_PROVIDER", "NAIP_EMBED_MODEL", "NAIP_EMBED_DIMENSIONS", "NAIP_EMBED_BASE_URL",
              "NAIP_EMBED_CACHE", "OPENAI_API_KEY", "VOYAGE_API_KEY")


@pytest.fixture()
def clean_env(monkeypatch):
    for name in EMBED_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_from_env_defaults(clean_env, fake_openai):
    emb = Embedder.from_env()
    assert isinstance(emb.provider, OpenAIProvider) and emb.provider.cache_id == "openai"
    assert emb.model == MODEL and emb.dimensions is None and isinstance(emb.cache, MemoryCache)


def test_from_env_reads_every_variable(clean_env, fake_openai, tmp_path):
    clean_env.setenv("NAIP_EMBED_PROVIDER", "OpenAI")
    clean_env.setenv("NAIP_EMBED_MODEL", "text-embedding-3-large")
    clean_env.setenv("NAIP_EMBED_DIMENSIONS", "256")
    clean_env.setenv("NAIP_EMBED_BASE_URL", "https://llm.example.internal/v1")
    clean_env.setenv("NAIP_EMBED_CACHE", f"sqlite:{tmp_path / 'e.sqlite'}")
    clean_env.setenv("OPENAI_API_KEY", "fake-key")
    emb = Embedder.from_env(purpose="search", max_retries=1)
    assert emb.model == "text-embedding-3-large" and emb.dimensions == 256 and emb.purpose == "search"
    assert emb.provider.cache_id == "openai:llm.example.internal"
    assert isinstance(emb.cache, SqliteCache)
    emb.embed(["x"])
    assert fake_openai.instances[0].kwargs["api_key"] == "fake-key"
    assert fake_openai.instances[0].kwargs["max_retries"] == 1
    emb.cache.close()


def test_from_env_voyage(clean_env, fake_voyage):
    clean_env.setenv("NAIP_EMBED_PROVIDER", "voyage")
    clean_env.setenv("VOYAGE_API_KEY", "fake-key")
    clean_env.setenv("NAIP_EMBED_CACHE", "none")
    emb = Embedder.from_env()
    assert isinstance(emb.provider, VoyageProvider) and emb.model == "voyage-3.5"
    assert isinstance(emb.cache, NoCache)
    emb.embed_query("q")
    assert fake_voyage.instances[0].kwargs["api_key"] == "fake-key"


def test_from_env_overrides_win(clean_env):
    clean_env.setenv("NAIP_EMBED_DIMENSIONS", "256")
    p = FakeProvider()
    cache = NoCache()
    emb = Embedder.from_env(provider=p, model="m", dimensions=None, cache=cache)
    assert emb.provider is p and emb.model == "m" and emb.dimensions is None and emb.cache is cache
    assert isinstance(Embedder.from_env(provider="fake").provider, FakeProvider)


def test_from_env_rejects_bad_values(clean_env):
    clean_env.setenv("NAIP_EMBED_PROVIDER", "cohere")
    with pytest.raises(ValueError, match="NAIP_EMBED_PROVIDER"):
        Embedder.from_env()
    clean_env.setenv("NAIP_EMBED_PROVIDER", "fake")
    clean_env.setenv("NAIP_EMBED_DIMENSIONS", "big")
    with pytest.raises(ConfigError, match="NAIP_EMBED_DIMENSIONS"):
        Embedder.from_env()
