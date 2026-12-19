"""Vector search over a Neo4j vector index: embed the query once, over-fetch, filter, rescore, cut to ``k``.

    hits = search(driver, "memory_embedding", "what did we decide?", embedder=emb, k=5,
                  match={"user_id": uid, "superseded_by": None},
                  rescore=lambda h: h.score * recency(h.properties["created_at"]))
    hits = await asearch(async_driver, "topic_embedding", qvec, k=10)

``target`` is a driver, a session, or a naip-neo4j client (anything with ``run()`` is used as a session;
anything else must have ``session()``). The query is one fixed Cypher statement: the index name, ``match``,
``properties`` and ``exclude`` are parameters, so nothing is built from strings.

The package does not import the neo4j driver. The query text and the vector are never logged or put on a span;
embedding a text query emits the embedder's usual ``llm`` event (none on a cache hit).
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

CYPHER = """\
CALL db.index.vector.queryNodes($index, $fetch, $vector)
YIELD node, score
WHERE all(key IN keys($match) WHERE CASE WHEN $match[key] IS NULL THEN node[key] IS NULL
                                    ELSE node[key] = $match[key] END)
RETURN elementId(node) AS element_id, labels(node) AS labels, score,
       [key IN coalesce($properties, keys(node)) WHERE NOT key IN $exclude | [key, node[key]]] AS properties
ORDER BY score DESC
"""


@dataclass(frozen=True)
class SearchHit:
    element_id: str
    labels: list[str]
    properties: dict[str, Any]   # the node's properties, less ``exclude`` (default: the ``embedding``)
    score: float                 # after ``rescore``; the index score when there is none
    raw_score: float             # the index's similarity score


def _vector(query: str | Sequence[float], embedder: Any) -> list[float] | None:
    """The query vector, or None when the text still has to be embedded."""
    if isinstance(query, str):
        if embedder is None:
            raise TypeError("a text query needs embedder=; or pass the query vector")
        return None
    if embedder is not None:
        raise TypeError("pass either a query vector or a text query with embedder=, not both")
    vec = [float(x) for x in query]
    if not vec:
        raise ValueError("the query vector is empty")
    return vec


def _check(k: int, overfetch: int) -> None:
    if k < 1:
        raise ValueError("k must be at least 1")
    if overfetch < 1:
        raise ValueError("overfetch must be at least 1")


def _params(index: str, vector: list[float], k: int, overfetch: int, match: Mapping[str, Any] | None,
            properties: Sequence[str] | None, exclude: Sequence[str]) -> dict[str, Any]:
    return {"index": index, "fetch": k * overfetch, "vector": vector, "match": dict(match or {}),
            "properties": None if properties is None else list(properties), "exclude": list(exclude)}


def _cut(records: Iterable[Any], k: int, filter: Callable[[SearchHit], bool] | None,
         rescore: Callable[[SearchHit], float] | None) -> list[SearchHit]:
    hits: list[SearchHit] = []
    for rec in records:
        raw = float(rec["score"])
        hit = SearchHit(rec["element_id"], list(rec["labels"]), {key: value for key, value in rec["properties"]},
                        raw, raw)
        if filter is not None and not filter(hit):
            continue
        if rescore is not None:
            hit = dataclasses.replace(hit, score=float(rescore(hit)))
        hits.append(hit)
    hits.sort(key=lambda h: h.score, reverse=True)   # stable: ties keep the index's order
    return hits[:k]


def _session_config(database: str | None) -> dict[str, Any]:
    return {"database": database} if database else {}


def search(target: Any, index: str, query: str | Sequence[float], *, k: int = 10, embedder: Any = None,
           overfetch: int = 3, match: Mapping[str, Any] | None = None,
           filter: Callable[[SearchHit], bool] | None = None, rescore: Callable[[SearchHit], float] | None = None,
           properties: Sequence[str] | None = None, exclude: Sequence[str] = ("embedding",),
           database: str | None = None) -> list[SearchHit]:
    """The ``k`` best nodes of ``index`` for ``query``, best first.

    ``query`` is a vector, or a text embedded once with ``embedder.embed_query()``. The index is asked for
    ``k * overfetch`` nodes; those whose properties don't equal every ``match`` value (``None`` means the
    property is absent) are dropped in Cypher, then ``filter(hit)`` drops more in Python, ``rescore(hit)``
    replaces each score, and the rest are sorted by score and cut to ``k``. Fewer than ``k`` come back when
    the filters drop more than the over-fetch covers. ``properties`` limits what is returned per node;
    ``exclude`` (default ``("embedding",)``) is never returned. ``database`` applies when ``target`` is a
    driver or client. Errors from the driver (e.g. a missing index) propagate.
    """
    _check(k, overfetch)
    vector = _vector(query, embedder)
    if vector is None:
        vector = embedder.embed_query(query)
    params = _params(index, vector, k, overfetch, match, properties, exclude)
    if hasattr(target, "run"):
        records = list(target.run(CYPHER, params))
    else:
        with target.session(**_session_config(database)) as session:
            records = list(session.run(CYPHER, params))
    return _cut(records, k, filter, rescore)


async def asearch(target: Any, index: str, query: str | Sequence[float], *, k: int = 10, embedder: Any = None,
                  overfetch: int = 3, match: Mapping[str, Any] | None = None,
                  filter: Callable[[SearchHit], bool] | None = None,
                  rescore: Callable[[SearchHit], float] | None = None, properties: Sequence[str] | None = None,
                  exclude: Sequence[str] = ("embedding",), database: str | None = None) -> list[SearchHit]:
    """``search()`` with an async driver, session or naip-neo4j ``AsyncNeo4j``.

    A text query is embedded in a worker thread (``Embedder`` is sync), so the event loop isn't blocked.
    ``filter`` and ``rescore`` are plain functions.
    """
    _check(k, overfetch)
    vector = _vector(query, embedder)
    if vector is None:
        vector = await asyncio.to_thread(embedder.embed_query, query)
    params = _params(index, vector, k, overfetch, match, properties, exclude)
    if hasattr(target, "run"):
        result = await target.run(CYPHER, params)
        records = [rec async for rec in result]
    else:
        async with target.session(**_session_config(database)) as session:
            result = await session.run(CYPHER, params)
            records = [rec async for rec in result]
    return _cut(records, k, filter, rescore)
