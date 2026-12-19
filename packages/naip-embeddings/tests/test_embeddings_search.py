"""search() / asearch(): a fake driver that applies the Cypher's semantics in Python. No database, no network."""

from __future__ import annotations

import asyncio
import math

import pytest

from naip.embeddings import Embedder, SearchHit, asearch, search
from naip.embeddings._search import CYPHER
from naip.embeddings.cache import NoCache
from naip.embeddings.providers import FakeProvider


def _cos(a, b):
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / (na * nb)


class FakeGraph:
    """Nodes in named indexes; ``query()`` does what CYPHER does on a real server."""

    def __init__(self, indexes: dict[str, list[dict]]):
        self.indexes = indexes
        self.calls: list[tuple[str, dict]] = []

    def query(self, cypher: str, params: dict) -> list[dict]:
        self.calls.append((cypher, params))
        assert cypher == CYPHER
        nodes = self.indexes[params["index"]]   # a missing index raises, as the server does
        scored = sorted(((n, (1 + _cos(params["vector"], n["props"]["embedding"])) / 2) for n in nodes),
                        key=lambda t: t[1], reverse=True)[: params["fetch"]]
        rows = []
        for node, score in scored:
            props = node["props"]
            if not all(props.get(key) is None if want is None else props.get(key) == want
                       for key, want in params["match"].items()):
                continue
            keys = params["properties"] if params["properties"] is not None else list(props)
            rows.append({"element_id": node["id"], "labels": node["labels"], "score": score,
                         "properties": [[key, props.get(key)] for key in keys if key not in params["exclude"]]})
        return rows


class FakeSession:
    def __init__(self, graph):
        self.graph = graph

    def run(self, cypher, params):
        return iter(self.graph.query(cypher, params))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeDriver:
    def __init__(self, graph):
        self.graph, self.configs = graph, []

    def session(self, **config):
        self.configs.append(config)
        return FakeSession(self.graph)


class FakeAsyncResult:
    def __init__(self, rows):
        self.rows = rows

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for row in self.rows:
            yield row


class FakeAsyncSession:
    def __init__(self, graph):
        self.graph = graph

    async def run(self, cypher, params):
        return FakeAsyncResult(self.graph.query(cypher, params))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeAsyncDriver:
    def __init__(self, graph):
        self.graph, self.configs = graph, []

    def session(self, **config):
        self.configs.append(config)
        return FakeAsyncSession(self.graph)


def _node(i, vec, **props):
    return {"id": f"4:x:{i}", "labels": ["Memory"], "props": {"id": i, "embedding": vec, **props}}


@pytest.fixture()
def graph():
    return FakeGraph({"mem": [
        _node(1, [1.0, 0.0], user_id="a", age=30),
        _node(2, [0.9, 0.1], user_id="b", age=1),
        _node(3, [0.8, 0.2], user_id="a", age=1, superseded_by="x"),
        _node(4, [0.7, 0.3], user_id="a", age=2),
        _node(5, [0.0, 1.0], user_id="a", age=0),
    ]})


def test_vector_query_returns_best_first_and_drops_the_embedding(graph):
    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=2)
    assert [h.properties["id"] for h in hits] == [1, 2]
    assert all(isinstance(h, SearchHit) for h in hits)
    assert hits[0].element_id == "4:x:1" and hits[0].labels == ["Memory"]
    assert "embedding" not in hits[0].properties
    assert hits[0].score == hits[0].raw_score == pytest.approx(1.0)
    _, params = graph.calls[0]
    assert params["fetch"] == 6 and params["index"] == "mem" and params["exclude"] == ["embedding"]


def test_match_filters_in_cypher_and_none_means_absent(graph):
    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=5, overfetch=1,
                  match={"user_id": "a", "superseded_by": None})
    # fetch=5 covers every node; user b and the superseded node are dropped
    assert [h.properties["id"] for h in hits] == [1, 4, 5]


def test_overfetch_bounds_what_filters_can_recover(graph):
    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=2, overfetch=1, match={"user_id": "b"})
    assert [h.properties["id"] for h in hits] == [2]
    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=1, overfetch=1, match={"user_id": "b"})
    assert hits == []   # node 2 is the second nearest; fetch=1 never saw it


def test_filter_then_rescore_then_cut(graph):
    seen = []

    def rescore(h):
        seen.append(h.properties["id"])
        return h.raw_score - h.properties["age"] / 100

    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=2, filter=lambda h: h.properties["user_id"] == "a",
                  rescore=rescore)
    assert 2 not in seen                      # filtered before rescore
    assert [h.properties["id"] for h in hits] == [3, 4]   # recency lifts 3 and 4 over the older 1
    assert hits[0].score == pytest.approx(hits[0].raw_score - 0.01)


def test_properties_limits_the_projection(graph):
    hits = search(FakeDriver(graph), "mem", [1.0, 0.0], k=1, properties=["id", "missing"])
    assert hits[0].properties == {"id": 1, "missing": None}


def test_text_query_is_embedded_once_with_the_embedder(graph):
    provider = FakeProvider(dimensions=2)
    emb = Embedder(provider, "fake-model", cache=NoCache())
    hits = search(FakeDriver(graph), "mem", "what did we decide?", embedder=emb, k=3)
    assert len(hits) == 3
    assert len(provider.requests) == 1
    _, params = graph.calls[0]
    assert params["vector"] == emb.embed_query("what did we decide?")


def test_session_target_and_database(graph):
    driver = FakeDriver(graph)
    search(driver, "mem", [1.0, 0.0], database="neo4j")
    search(driver, "mem", [1.0, 0.0])
    assert driver.configs == [{"database": "neo4j"}, {}]
    hits = search(FakeSession(graph), "mem", [1.0, 0.0], k=1)
    assert hits[0].properties["id"] == 1


def test_query_is_fixed_cypher_with_parameters(graph):
    with pytest.raises(KeyError):   # the fake's "no such index"; the name never reaches the Cypher text
        search(FakeDriver(graph), "mem') YIELD x //", [1.0, 0.0])
    cypher, params = graph.calls[-1]
    assert cypher == CYPHER and params["index"] == "mem') YIELD x //"


@pytest.mark.parametrize("kwargs, exc", [
    ({"query": "text"}, TypeError),
    ({"query": [1.0, 0.0], "embedder": object()}, TypeError),
    ({"query": []}, ValueError),
    ({"query": [1.0, 0.0], "k": 0}, ValueError),
    ({"query": [1.0, 0.0], "overfetch": 0}, ValueError),
])
def test_bad_arguments(graph, kwargs, exc):
    with pytest.raises(exc):
        search(FakeDriver(graph), "mem", **kwargs)
    assert graph.calls == []


def test_asearch_driver_and_session(graph):
    provider = FakeProvider(dimensions=2)
    emb = Embedder(provider, "fake-model", cache=NoCache())
    driver = FakeAsyncDriver(graph)

    async def go():
        a = await asearch(driver, "mem", [1.0, 0.0], k=3, match={"user_id": "a"}, database="db1",
                          rescore=lambda h: -h.properties["id"])
        b = await asearch(FakeAsyncSession(graph), "mem", "query text", embedder=emb, k=2)
        return a, b

    a, b = asyncio.run(go())
    assert [h.properties["id"] for h in a] == [1, 3, 4]   # rescore ranks by -id
    assert [h.score for h in a] == [-1, -3, -4]
    assert driver.configs == [{"database": "db1"}]
    assert len(b) == 2 and len(provider.requests) == 1


def test_asearch_validates_before_querying(graph):
    with pytest.raises(TypeError):
        asyncio.run(asearch(FakeAsyncDriver(graph), "mem", "text"))
    assert graph.calls == []
