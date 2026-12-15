"""naip-neo4j: one Neo4j driver wrapper for every app, sync and async.

    from naip.neo4j import Neo4j, get_client, close_all, jsonable

    client = get_client()                                   # cached, from NEO4J_* in the environment
    rows = client.read("MATCH (p:Person) RETURN p LIMIT $n", n=5)
    client.write("MERGE (p:Person {id: $id})", id="a1")     # -> {"nodes_created": 1, ...}
    client.batch("UNWIND $rows AS row MERGE (p:Person {id: row.id})", people)   # -> rows sent
    json.dumps(jsonable(rows))

Settings come from ``NEO4J_URI``, ``NEO4J_USERNAME``, ``NEO4J_PASSWORD`` and ``NEO4J_DATABASE`` (default
``neo4j``) through naip-config; constructor arguments override them. The driver gets Aura-safe defaults
(liveness check, connection lifetime, managed-transaction retry time), each overridable. With naip-obs
installed, ``read``, ``write`` and ``batch`` record a ``neo4j.<op>`` step span with the query (string
literals masked, truncated) and counts; parameter values are never recorded.
"""

from __future__ import annotations

from naip.neo4j._base import (
    CONNECTION_ACQUISITION_TIMEOUT_S,
    LIVENESS_CHECK_TIMEOUT_S,
    MAX_CONNECTION_LIFETIME_S,
    MAX_TRANSACTION_RETRY_TIME_S,
    RETRYABLE_ERRORS,
)
from naip.neo4j._json import jsonable
from naip.neo4j.aio import AsyncNeo4j, aclose_all, get_async_client
from naip.neo4j.client import Neo4j, close_all, get_client

__version__ = "0.1.1"

__all__ = ["CONNECTION_ACQUISITION_TIMEOUT_S", "LIVENESS_CHECK_TIMEOUT_S", "MAX_CONNECTION_LIFETIME_S",
           "MAX_TRANSACTION_RETRY_TIME_S", "RETRYABLE_ERRORS", "AsyncNeo4j", "Neo4j", "aclose_all", "close_all",
           "get_async_client", "get_client", "jsonable"]
