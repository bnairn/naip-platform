# naip-neo4j changelog

## 0.1.1 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links. No code change.

## 0.1.0 (2026-12-15)
- New package (#33): one Neo4j driver wrapper for the apps, sync (`Neo4j`, `get_client()`, `close_all()`)
  and async (`AsyncNeo4j`, `get_async_client()`, `aclose_all()`). Depends on `neo4j>=5.20` and
  `naip-config>=0.1.0` (core only).
- Settings from `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` and `NEO4J_DATABASE` (default `neo4j`) through
  naip-config; constructor arguments override them. Missing settings raise one `ConfigError` listing each.
  `repr()` never shows the password.
- Aura-safe driver defaults from workgraph's batch ingester, each a constructor argument:
  `liveness_check_timeout=30`, `max_connection_lifetime=900`, `connection_acquisition_timeout=60`,
  `max_transaction_retry_time=30`, `keep_alive=True`. Other driver options pass through.
- `read` (routed to readers, returns `list[dict]`), `write` (returns the summary counters), `batch(cypher, rows,
  batch_size=1000)` (one transaction per chunk, rows as `$rows`, returns the rows sent), `verify()` (never
  raises) and `session()` scoped to the configured database. Async has `read`, `write`, `verify` and
  `session`; no async `batch` yet.
- `read`, `write` and `batch` use managed transactions (`execute_query`), which the driver retries.
  `Neo4j.run_retryable(fn)` retries a plain `session.run` block on `SessionExpired`, `ServiceUnavailable` and
  `TransientError` only (3 attempts, doubling delay capped at 10 s), with a fresh session each attempt. `reconnect=True` also reopens
  the driver between attempts, for single-threaded jobs only.
  Other errors raise at once.
- `jsonable(value)`: `Node`, `Relationship`, `Path`, `DateTime`, `Date`, `Time`, `Duration`, `Point`, `Record`,
  bytes and nested lists and maps as JSON-safe values.
- With naip-obs installed, `read`, `write` and `batch` open a `neo4j.<op>` step span (no event) with the
  query (string literals masked as `'?'`, truncated to 200 characters), the database and counts. Parameter
  values are never recorded. Without naip-obs they do nothing extra.
