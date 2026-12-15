# naip-neo4j

One Neo4j driver wrapper for every app, sync and async, with Aura-safe defaults, narrow bounded retries and
JSON-safe values. Depends on the `neo4j` driver and naip-config's core.

```python
import json
from naip.neo4j import Neo4j, get_client, close_all, jsonable

client = get_client()                    # cached, built lazily from NEO4J_* in the environment
client = Neo4j(uri="bolt://localhost:7687", user="neo4j", password="...", database="neo4j")

client.verify()                                              # True/False, never raises
rows = client.read("MATCH (p:Person {id: $id}) RETURN p", id="a1")      # list[dict], routed to readers
client.write("MERGE (p:Person {id: $id}) SET p.name = $name", id="a1", name="Ada")   # {"nodes_created": 1, ...}
client.batch("UNWIND $rows AS row MERGE (p:Person {id: row.id})", people, batch_size=1000)   # rows sent
with client.session() as s:                                  # on the configured database
    s.run("...")
json.dumps(jsonable(rows))
close_all()                                                  # shutdown hooks and tests
```

Async, with the same settings and defaults:

```python
from naip.neo4j import AsyncNeo4j, get_async_client, aclose_all

client = get_async_client()              # one per event loop
rows = await client.read("MATCH (n) RETURN n LIMIT 5")       # RoutingControl.READ
await client.write("CREATE (:N)")
async with client.session() as s: ...
await aclose_all()
```

## Settings

| Env | Default | Constructor argument |
|---|---|---|
| `NEO4J_URI` | required | `uri` |
| `NEO4J_USERNAME` | required | `user` |
| `NEO4J_PASSWORD` | required | `password` |
| `NEO4J_DATABASE` | `neo4j` | `database` |

Read through naip-config, so blank counts as unset and the missing ones are listed in one `ConfigError`.

Driver defaults for Aura (each is a keyword argument; any other driver option passes through):

| Option | Default | Why |
|---|---|---|
| `liveness_check_timeout` | 30 s | test a pooled connection idle longer than this before reusing it; Aura drops idle connections |
| `max_connection_lifetime` | 900 s | recycle connections before Aura closes them (driver default 3600) |
| `connection_acquisition_timeout` | 60 s | |
| `max_transaction_retry_time` | 30 s | how long the driver retries a managed transaction |
| `keep_alive` | `True` | |

## Retries

`read`, `write` and `batch` run managed transactions, so the driver retries them. Code that uses plain
`session.run` isn't retried by the driver; wrap it:

```python
client.run_retryable(lambda s: s.run("MERGE (p:Person {id: $id})", id="a1").consume())
```

`run_retryable(work, attempts=3, base_delay=1.0, max_delay=10.0, reconnect=False)` retries on
`SessionExpired`, `ServiceUnavailable` and `TransientError` only, with a fresh session each time.
`reconnect=True` also closes and reopens the driver between attempts (workgraph's old behaviour); use it only
in a single-threaded job, because closing a shared driver breaks every other thread's query in flight. A syntax error or constraint violation raises at once. `work` must be
idempotent (`MERGE`, not appends or increments): a retry runs it again from the start. Sync only in 0.1.0.

## JSON

`jsonable(value)` converts `Node` (`id`, `labels`, `properties`), `Relationship` (`id`, `type`, `start`, `end`,
`properties`), `Path`, `DateTime`/`Date`/`Time`/`Duration` (ISO 8601), `Point` (`srid`, `coordinates`),
`Record`, bytes (base64) and nested lists and maps. Anything else unknown becomes `str(value)`.

## Tracing

With naip-obs installed, `read`, `write` and `batch` open a `neo4j.read`/`neo4j.write`/`neo4j.batch` step
span (no dashboard event) with the query, the database and counts (rows, batches, update counters). The
query has its string literals replaced by `'?'` and is cut at 200 characters; parameter values are never
recorded. Pass values as parameters, not inline. Without naip-obs nothing extra happens.

## Tests

The unit tests use a fake driver. `tests/test_neo4j_integration.py` runs against a real Neo4j when
`NEO4J_URI`, `NEO4J_USERNAME` and `NEO4J_PASSWORD` are set: it creates and then deletes nodes labelled
`NaipNeo4jIntegrationTest`, so use a scratch database.

Not in scope: ORM, schema or constraint management, domain models, vector search, field encryption.
