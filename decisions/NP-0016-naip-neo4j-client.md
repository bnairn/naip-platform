# NP-0016: One Neo4j client: managed transactions, narrow retries, step spans with masked queries

**Status:** Proposed (2026-12-15), in the PR for naip-platform#33. Accepted when Bryan merges it, which is
also the naip-neo4j 0.1.0 release.

**Context.** Four apps and services each have their own Neo4j driver and session code (#33). The most mature
is workgraph's `db.py`: Aura-tuned driver settings, added after a drain died an hour in with `SessionExpired`
on 2026-09-01, plus a `run_retryable` for its many plain `session.run` calls, which the driver doesn't retry.

**Decision.**
- `read`, `write` and `batch` call `driver.execute_query`, a managed transaction the driver retries for up to
  `max_transaction_retry_time`. `read` routes to readers (`RoutingControl.READ`). `batch` is one
  `execute_query` per chunk, so each chunk commits on its own and a failure loses at most one chunk.
- The driver defaults are workgraph's values (liveness check 30 s, lifetime 900 s, acquisition 60 s, retry
  time 30 s, keep-alive), each an argument.
- `run_retryable` keeps workgraph's narrow rule: `SessionExpired`, `ServiceUnavailable` and `TransientError`
  only, and a bounded number of attempts. It is a method of the client, with the backoff capped at 10 s.
  Unlike workgraph, it doesn't close the driver between attempts by default: the client is shared, and in a
  threaded web service closing it would break every other request's query. `reconnect=True` keeps
  workgraph's behaviour for single-threaded batch jobs.
- Spans are naip-obs `step` spans, so they emit no event and the event schema is unchanged. The query is
  recorded with string literals replaced by `'?'` and cut at 200 characters, never with parameter values:
  #33 asked for the query, and NP-0005 keeps user data out of telemetry, which an inline literal could be.
- Settings go through naip-config's core (`require`, `env_str`, `names`), not its pydantic `settings` extra,
  so the package adds only the `neo4j` driver.

**Alternatives.** Separate `execute_read`/`execute_write` transaction functions give the same retries with
more code; `execute_query` is what the read-only MCP server already uses. A `tool` span would put every query
on the dashboards as a tool call. Recording the raw query would be simpler but could carry inline values.

**Consequences.**
- Apps that move onto naip-neo4j get the Aura defaults and retries without copying them; each move is its own
  PR in its own repo.
- A query that interpolates values into the Cypher still shows its numbers in the span; strings are masked.
- No async `run_retryable` or `batch` in 0.1.0: the async user is a read-only server.
