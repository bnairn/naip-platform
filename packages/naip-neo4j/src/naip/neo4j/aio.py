"""The async client: ``AsyncNeo4j``, the cached ``get_async_client()``, ``aclose_all()``.

Same settings, defaults and behaviour as the sync ``Neo4j``. An async driver belongs to the event loop it
was first used on, so use one client per loop (``get_async_client()`` suits a server's single loop).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Self

from naip.neo4j._base import ClientBase, counters, log, span
from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncSession, RoutingControl


class AsyncNeo4j(ClientBase):
    """``read``, ``write``, ``verify`` and ``session`` as coroutines. Constructor as for ``Neo4j``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._driver: AsyncDriver | None = None

    @property
    def driver(self) -> AsyncDriver:
        if self._driver is None:  # no await between check and set, so no lock is needed on one loop
            self._driver = AsyncGraphDatabase.driver(self.uri, auth=self.auth, **self.driver_config)
        return self._driver

    async def close(self) -> None:
        """Close the driver. The next call opens a new one. Never raises."""
        driver, self._driver = self._driver, None
        if driver is not None:
            try:
                await driver.close()
            except Exception as exc:  # noqa: BLE001 - called on error paths
                log.warning("naip.neo4j: error closing the async driver (%s)", type(exc).__name__)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def verify(self) -> bool:
        """True if the server answers. Never raises."""
        try:
            await self.driver.verify_connectivity()
        except Exception as exc:  # noqa: BLE001 - a health check reports, it doesn't raise
            return self._unreachable(exc)
        return True

    @asynccontextmanager
    async def session(self, **config: Any) -> AsyncIterator[AsyncSession]:
        """A session on the configured database (``database=`` overrides it)."""
        config.setdefault("database", self.database)
        async with self.driver.session(**config) as s:
            yield s

    async def read(self, cypher: str, /, **params: Any) -> list[dict[str, Any]]:
        """Rows as dicts of driver values, routed to a reader (``RoutingControl.READ``)."""
        with span("read", cypher, self.database) as s:
            records, _, _ = await self.driver.execute_query(cypher, params, database_=self.database,
                                                            routing_=RoutingControl.READ)
            s.set(rows=len(records))
            return [dict(r.items()) for r in records]

    async def write(self, cypher: str, /, **params: Any) -> dict[str, int]:
        """The summary counters (``nodes_created``, ``properties_set``, ...)."""
        with span("write", cypher, self.database) as s:
            _, summary, _ = await self.driver.execute_query(cypher, params, database_=self.database,
                                                            routing_=RoutingControl.WRITE)
            result = counters(summary)
            s.set(**result)
            return result


_client: AsyncNeo4j | None = None


def get_async_client() -> AsyncNeo4j:
    """The process-wide async client, built from the environment on first call."""
    global _client
    if _client is None:
        _client = AsyncNeo4j()
    return _client


async def aclose_all() -> None:
    """Close the client ``get_async_client()`` returned and forget it."""
    global _client
    client, _client = _client, None
    if client is not None:
        await client.close()
