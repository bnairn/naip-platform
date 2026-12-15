"""The sync client: ``Neo4j``, the cached ``get_client()``, ``close_all()``."""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Self, TypeVar

from naip.neo4j._base import RETRYABLE_ERRORS, ClientBase, counters, log, retry_delay, span
from neo4j import Driver, GraphDatabase, RoutingControl, Session

T = TypeVar("T")


class Neo4j(ClientBase):
    """One driver for one database. The driver is created on first use and is thread-safe.

        client = Neo4j()                                   # NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD, NEO4J_DATABASE
        client = Neo4j(uri=..., user=..., password=..., database="neo4j")
        rows = client.read("MATCH (p:Person {name: $name}) RETURN p", name="Ada")

    ``read``, ``write`` and ``batch`` run managed transactions, which the driver retries for up to
    ``max_transaction_retry_time`` seconds. Wrap plain ``session.run`` blocks in ``run_retryable``.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._driver: Driver | None = None
        self._lock = threading.Lock()

    @property
    def driver(self) -> Driver:
        with self._lock:
            if self._driver is None:
                self._driver = GraphDatabase.driver(self.uri, auth=self.auth, **self.driver_config)
            return self._driver

    def close(self) -> None:
        """Close the driver. The next call opens a new one. Never raises."""
        with self._lock:
            driver, self._driver = self._driver, None
        if driver is not None:
            try:
                driver.close()
            except Exception as exc:  # noqa: BLE001 - called on error paths; the pool is already unhappy
                log.warning("naip.neo4j: error closing the driver (%s)", type(exc).__name__)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def verify(self) -> bool:
        """True if the server answers. Never raises."""
        try:
            self.driver.verify_connectivity()
        except Exception as exc:  # noqa: BLE001 - a health check reports, it doesn't raise
            return self._unreachable(exc)
        return True

    @contextmanager
    def session(self, **config: Any) -> Iterator[Session]:
        """A session on the configured database (``database=`` overrides it)."""
        config.setdefault("database", self.database)
        with self.driver.session(**config) as s:
            yield s

    def read(self, cypher: str, /, **params: Any) -> list[dict[str, Any]]:
        """Rows as dicts of driver values (use ``jsonable`` for JSON). Routed to a reader."""
        with span("read", cypher, self.database) as s:
            records, _, _ = self.driver.execute_query(cypher, params, database_=self.database,
                                                      routing_=RoutingControl.READ)
            s.set(rows=len(records))
            return [dict(r.items()) for r in records]

    def write(self, cypher: str, /, **params: Any) -> dict[str, int]:
        """The summary counters (``nodes_created``, ``properties_set``, ...)."""
        with span("write", cypher, self.database) as s:
            _, summary, _ = self.driver.execute_query(cypher, params, database_=self.database,
                                                      routing_=RoutingControl.WRITE)
            result = counters(summary)
            s.set(**result)
            return result

    def batch(self, cypher: str, rows: Iterable[Any], batch_size: int = 1000, **params: Any) -> int:
        """Run ``cypher`` once per ``batch_size`` rows, each in its own transaction, with the rows as ``$rows``.

            client.batch("UNWIND $rows AS row MERGE (p:Person {id: row.id}) SET p.name = row.name", people)

        Returns the number of rows sent. Extra keyword arguments are passed as parameters to every batch.
        """
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        sent = batches = 0
        with span("batch", cypher, self.database) as s:
            iterator = iter(rows)
            while chunk := list(itertools.islice(iterator, batch_size)):
                self.driver.execute_query(cypher, {**params, "rows": chunk}, database_=self.database,
                                          routing_=RoutingControl.WRITE)
                sent += len(chunk)
                batches += 1
            s.set(rows=sent, batches=batches)
        return sent

    def run_retryable(self, work: Callable[[Session], T], attempts: int = 3, base_delay: float = 1.0,
                      max_delay: float = 10.0, *, reconnect: bool = False) -> T:
        """``work(session)`` with a fresh session, retried on ``SessionExpired``, ``ServiceUnavailable`` and
        ``TransientError`` only, up to ``attempts`` times in all, with doubling delays capped at ``max_delay``.

        For plain ``session.run`` code, which the driver doesn't retry. **``work`` must be idempotent**: a retry
        runs it again from the start (``MERGE`` is safe; appending or incrementing is not). Other errors raise
        at once. Each retry uses a fresh session; the driver drops a connection that failed this way from its
        pool. ``reconnect=True`` also closes and reopens the whole driver between attempts. Use it only where
        nothing else shares the client (a single-threaded batch job): closing the driver breaks every query in
        flight on other threads.
        """
        if attempts < 1:
            raise ValueError("attempts must be at least 1")
        for attempt in range(1, attempts + 1):
            try:
                with self.session() as s:
                    return work(s)
            except RETRYABLE_ERRORS as exc:
                if attempt == attempts:
                    raise
                delay = retry_delay(attempt, base_delay, max_delay)
                log.warning("naip.neo4j: %s, attempt %d/%d; reconnecting in %.1fs",
                            type(exc).__name__, attempt, attempts, delay)
                if reconnect:
                    self.close()
                time.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover


_client: Neo4j | None = None
_client_lock = threading.Lock()


def get_client() -> Neo4j:
    """The process-wide client, built from the environment on first call."""
    global _client
    with _client_lock:
        if _client is None:
            _client = Neo4j()
        return _client


def close_all() -> None:
    """Close the client ``get_client()`` returned and forget it. For shutdown hooks and tests.

    Async clients need ``await aclose_all()``.
    """
    global _client
    with _client_lock:
        client, _client = _client, None
    if client is not None:
        client.close()
