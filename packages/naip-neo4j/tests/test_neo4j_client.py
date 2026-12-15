"""Offline tests: a fake driver stands in for neo4j's, so nothing connects to a server."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from neo4j import AsyncGraphDatabase, GraphDatabase, RoutingControl
from neo4j.exceptions import CypherSyntaxError, ServiceUnavailable, SessionExpired, TransientError

import naip.neo4j as nn
from naip.config import ConfigError
from naip.neo4j import _base, aio, client

ENV = {"NEO4J_URI": "neo4j+s://example.databases.neo4j.io", "NEO4J_USERNAME": "neo4j", "NEO4J_PASSWORD": "fake-pw"}


class FakeRecord(dict):
    pass


class FakeDriver:
    def __init__(self, uri: str, auth: tuple[str, str], **config: Any) -> None:
        self.uri, self.auth, self.config = uri, auth, config
        self.queries: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.sessions: list[dict[str, Any]] = []
        self.records: list[FakeRecord] = []
        self.counters = SimpleNamespace(nodes_created=2, properties_set=3)
        self.unreachable = False
        self.closed = False
        self.session_errors: list[Exception] = []

    def _execute(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        self.queries.append((query, dict(parameters or {}), kwargs))
        return self.records, SimpleNamespace(counters=self.counters), ["n"]

    def execute_query(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        return self._execute(query, parameters, **kwargs)

    def verify_connectivity(self) -> None:
        if self.unreachable:
            raise ServiceUnavailable("Couldn't connect")

    @contextmanager
    def session(self, **config: Any):
        self.sessions.append(config)
        if self.session_errors:
            raise self.session_errors.pop(0)
        yield SimpleNamespace(config=config)

    def close(self) -> None:
        self.closed = True


class FakeAsyncDriver(FakeDriver):
    async def execute_query(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        return self._execute(query, parameters, **kwargs)

    async def verify_connectivity(self) -> None:
        FakeDriver.verify_connectivity(self)

    @asynccontextmanager
    async def session(self, **config: Any):
        self.sessions.append(config)
        yield SimpleNamespace(config=config)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def drivers(monkeypatch: pytest.MonkeyPatch) -> list[FakeDriver]:
    """Every driver the clients open, in order. Also sets the NEO4J_* environment."""
    made: list[FakeDriver] = []

    def factory(cls: type[FakeDriver]):
        def make(uri: str, auth: tuple[str, str], **config: Any) -> FakeDriver:
            made.append(cls(uri, auth, **config))
            return made[-1]
        return make

    monkeypatch.setattr(GraphDatabase, "driver", factory(FakeDriver))
    monkeypatch.setattr(AsyncGraphDatabase, "driver", factory(FakeAsyncDriver))
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("NEO4J_DATABASE", raising=False)
    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    yield made
    client.close_all()
    asyncio.run(aio.aclose_all())


# Settings and defaults


def test_settings_come_from_the_environment(drivers):
    c = nn.Neo4j()
    assert (c.uri, c.user, c.database) == (ENV["NEO4J_URI"], "neo4j", "neo4j")
    assert c.auth == ("neo4j", "fake-pw")


def test_arguments_override_the_environment(drivers, monkeypatch):
    monkeypatch.setenv("NEO4J_DATABASE", "envdb")
    assert nn.Neo4j().database == "envdb"
    c = nn.Neo4j(uri="bolt://localhost:7687", user="u", password="p", database="other")
    assert (c.uri, c.auth, c.database) == ("bolt://localhost:7687", ("u", "p"), "other")


def test_missing_settings_raise_one_error_naming_each():
    with pytest.raises(ConfigError) as info:
        nn.Neo4j(environ={})
    assert info.value.missing == ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD")
    with pytest.raises(ConfigError) as info:
        nn.Neo4j(uri="bolt://x", environ={"NEO4J_USERNAME": "u"})
    assert info.value.missing == ("NEO4J_PASSWORD",)


def test_repr_never_shows_the_password(drivers):
    assert "fake-pw" not in repr(nn.Neo4j())
    assert "fake-pw" not in repr(nn.AsyncNeo4j())


def test_aura_safe_driver_defaults_are_passed_and_overridable(drivers):
    nn.Neo4j().verify()
    config = drivers[-1].config
    assert config == {"liveness_check_timeout": 30.0, "max_connection_lifetime": 900.0,
                      "connection_acquisition_timeout": 60.0, "max_transaction_retry_time": 30.0,
                      "keep_alive": True}
    assert config["liveness_check_timeout"] < config["max_connection_lifetime"] < 3600
    nn.Neo4j(max_connection_lifetime=300, max_transaction_retry_time=5, user_agent="x").verify()
    assert drivers[-1].config["max_connection_lifetime"] == 300
    assert drivers[-1].config["max_transaction_retry_time"] == 5
    assert drivers[-1].config["user_agent"] == "x"


def test_sync_and_async_share_settings_and_defaults(drivers):
    sync, async_ = nn.Neo4j(), nn.AsyncNeo4j()
    assert (sync.uri, sync.auth, sync.database, sync.driver_config) == (
        async_.uri, async_.auth, async_.database, async_.driver_config)


# Sync operations


def test_driver_is_created_once_and_lazily(drivers):
    c = nn.Neo4j()
    assert drivers == []
    assert c.driver is c.driver
    assert len(drivers) == 1
    assert drivers[0].auth == ("neo4j", "fake-pw")


def test_read_routes_to_readers_and_returns_dicts(drivers):
    c = nn.Neo4j(database="db1")
    c.driver.records = [FakeRecord(name="Ada"), FakeRecord(name="Bob")]
    assert c.read("MATCH (p) WHERE p.name = $name RETURN p.name AS name", name="Ada") == [
        {"name": "Ada"}, {"name": "Bob"}]
    _, params, kwargs = drivers[0].queries[0]
    assert params == {"name": "Ada"}
    assert kwargs == {"database_": "db1", "routing_": RoutingControl.READ}


def test_a_parameter_may_be_called_cypher(drivers):
    nn.Neo4j().read("RETURN $cypher", cypher="x")
    assert drivers[0].queries[0][1] == {"cypher": "x"}


def test_write_returns_the_summary_counters(drivers):
    result = nn.Neo4j().write("MERGE (p:Person {id: $id}) SET p.a = 1, p.b = 2", id="a1")
    assert result["nodes_created"] == 2
    assert result["properties_set"] == 3
    assert result["relationships_created"] == 0
    assert set(result) == set(_base.COUNTER_FIELDS)
    assert drivers[0].queries[0][2]["routing_"] == RoutingControl.WRITE


def test_batch_of_5000_rows_is_5_transactions(drivers):
    rows = ({"id": i} for i in range(5000))
    assert nn.Neo4j().batch("UNWIND $rows AS row MERGE (:N {id: row.id})", rows, batch_size=1000) == 5000
    queries = drivers[0].queries
    assert len(queries) == 5
    assert [len(params["rows"]) for _, params, _ in queries] == [1000] * 5
    assert queries[-1][1]["rows"][-1] == {"id": 4999}
    assert all(kwargs["routing_"] == RoutingControl.WRITE for _, _, kwargs in queries)


def test_batch_with_a_partial_last_chunk_and_shared_params(drivers):
    c = nn.Neo4j()
    assert c.batch("UNWIND $rows AS row MERGE (:N {id: row, src: $src})", range(2500), src="test") == 2500
    assert [len(p["rows"]) for _, p, _ in drivers[0].queries] == [1000, 1000, 500]
    assert all(p["src"] == "test" for _, p, _ in drivers[0].queries)
    assert c.batch("UNWIND $rows AS row RETURN row", []) == 0
    assert len(drivers[0].queries) == 3
    with pytest.raises(ValueError):
        c.batch("UNWIND $rows AS row RETURN row", [1], batch_size=0)


def test_verify_returns_false_when_the_server_is_unreachable(drivers, caplog):
    c = nn.Neo4j()
    assert c.verify() is True
    c.driver.unreachable = True
    with caplog.at_level(logging.WARNING, logger="naip.neo4j"):
        assert c.verify() is False
    assert "ServiceUnavailable" in caplog.text
    assert "fake-pw" not in caplog.text


def test_verify_never_raises_even_when_the_driver_cannot_be_built(drivers, monkeypatch):
    def broken(*args: Any, **kwargs: Any) -> None:
        raise ValueError("bad scheme")
    monkeypatch.setattr(GraphDatabase, "driver", broken)
    assert nn.Neo4j(uri="nope://x").verify() is False


def test_session_is_scoped_to_the_configured_database(drivers):
    c = nn.Neo4j(database="db2")
    with c.session() as s:
        assert s.config == {"database": "db2"}
    with c.session(database="system", fetch_size=10) as s:
        assert s.config == {"database": "system", "fetch_size": 10}


@pytest.mark.parametrize("error", [SessionExpired("gone"), ServiceUnavailable("down"), TransientError("busy")])
def test_run_retryable_retries_each_transient_error_then_succeeds(drivers, error):
    c = nn.Neo4j()
    calls: list[Any] = []

    def work(session: Any) -> str:
        calls.append(session)
        if len(calls) == 1:
            raise error
        return "ok"

    assert c.run_retryable(work) == "ok"
    assert len(calls) == 2
    # By default the shared driver stays open: closing it would break other threads' queries.
    assert len(drivers) == 1 and not drivers[0].closed


def test_run_retryable_reconnect_reopens_the_driver(drivers):
    c = nn.Neo4j()
    calls: list[Any] = []

    def work(session: Any) -> str:
        calls.append(session)
        if len(calls) == 1:
            raise SessionExpired("gone")
        return "ok"

    assert c.run_retryable(work, reconnect=True) == "ok"
    assert len(drivers) == 2
    assert drivers[0].closed and not drivers[1].closed


def test_run_retryable_does_not_retry_a_syntax_error(drivers):
    calls: list[Any] = []

    def work(session: Any) -> None:
        calls.append(session)
        raise CypherSyntaxError("Invalid input")

    with pytest.raises(CypherSyntaxError):
        nn.Neo4j().run_retryable(work)
    assert len(calls) == 1
    assert len(drivers) == 1


def test_run_retryable_gives_up_after_the_last_attempt_with_bounded_backoff(drivers, monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(client.time, "sleep", sleeps.append)
    calls: list[Any] = []

    def work(session: Any) -> None:
        calls.append(session)
        raise SessionExpired("gone")

    with pytest.raises(SessionExpired):
        nn.Neo4j().run_retryable(work, attempts=5, base_delay=2.0, max_delay=5.0)
    assert len(calls) == 5
    assert sleeps == [2.0, 4.0, 5.0, 5.0]
    with pytest.raises(ValueError):
        nn.Neo4j().run_retryable(work, attempts=0)


def test_run_retryable_retries_a_failure_to_open_the_session(drivers):
    c = nn.Neo4j()
    c.driver.session_errors.append(ServiceUnavailable("down"))
    assert c.run_retryable(lambda s: s.config["database"]) == "neo4j"


def test_close_is_safe_when_closing_fails(drivers, caplog):
    c = nn.Neo4j()
    driver = c.driver

    def fail() -> None:
        raise OSError("socket")
    driver.close = fail
    with caplog.at_level(logging.WARNING, logger="naip.neo4j"):
        c.close()
    assert "OSError" in caplog.text
    c.close()  # nothing open: no-op
    with nn.Neo4j() as scoped:
        scoped.verify()
    assert drivers[-1].closed


def test_get_client_is_cached_until_close_all(drivers):
    first = nn.get_client()
    assert nn.get_client() is first
    first.verify()
    nn.close_all()
    assert drivers[0].closed
    assert nn.get_client() is not first
    nn.close_all()
    nn.close_all()  # nothing cached: no-op


# Async


def test_async_read_write_verify_and_session(drivers):
    async def scenario() -> None:
        c = nn.AsyncNeo4j(database="db3")
        c.driver.records = [FakeRecord(n=1)]
        assert await c.read("RETURN $n AS n", n=1) == [{"n": 1}]
        assert drivers[0].queries[0][2] == {"database_": "db3", "routing_": RoutingControl.READ}
        result = await c.write("CREATE (:N)")
        assert result["nodes_created"] == 2
        assert drivers[0].queries[1][2]["routing_"] == RoutingControl.WRITE
        assert await c.verify() is True
        c.driver.unreachable = True
        assert await c.verify() is False
        async with c.session() as s:
            assert s.config == {"database": "db3"}
        await c.close()
        assert drivers[0].closed
        assert drivers[0].config["liveness_check_timeout"] == 30.0

    asyncio.run(scenario())


def test_async_close_is_safe_and_get_async_client_is_cached(drivers, caplog):
    async def scenario() -> None:
        first = nn.get_async_client()
        assert nn.get_async_client() is first
        driver = first.driver

        async def fail() -> None:
            raise OSError("socket")
        driver.close = fail
        with caplog.at_level(logging.WARNING, logger="naip.neo4j"):
            await nn.aclose_all()
        assert "OSError" in caplog.text
        assert nn.get_async_client() is not first
        async with nn.AsyncNeo4j() as scoped:
            await scoped.verify()
        assert drivers[-1].closed

    asyncio.run(scenario())


# Spans


class FakeSpan:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def set(self, **values: Any) -> None:
        self.values.update(values)


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], FakeSpan]]:
    opened: list[tuple[str, dict[str, Any], FakeSpan]] = []

    @contextmanager
    def step(name: str, **metadata: Any):
        opened.append((name, metadata, FakeSpan()))
        yield opened[-1][2]

    monkeypatch.setattr(_base, "_obs_step", step)
    return opened


def test_operations_record_a_span_with_the_query_and_counts_but_no_parameters(drivers, spans):
    c = nn.Neo4j()
    c.driver.records = [FakeRecord(x=1)]
    c.read("MATCH (p {email: 'ada@example.com'}) WHERE p.name = $name RETURN p", name="Ada Secret")
    c.write("MERGE (p:P {id: $id})", id="secret-id")
    c.batch("UNWIND $rows AS row MERGE (:N {id: row})", range(3), batch_size=2)
    assert [name for name, _, _ in spans] == ["neo4j.read", "neo4j.write", "neo4j.batch"]
    read_meta = spans[0][1]
    assert read_meta == {"query": "MATCH (p {email: '?'}) WHERE p.name = $name RETURN p", "database": "neo4j"}
    assert spans[0][2].values == {"rows": 1}
    assert spans[1][2].values["nodes_created"] == 2
    assert spans[2][2].values == {"rows": 3, "batches": 2}
    recorded = repr(spans)
    for secret in ("Ada Secret", "secret-id", "ada@example.com"):
        assert secret not in recorded


def test_async_operations_record_spans(drivers, spans):
    async def scenario() -> None:
        c = nn.AsyncNeo4j()
        await c.read("RETURN 1")
        await c.write("CREATE (:N)")

    asyncio.run(scenario())
    assert [name for name, _, _ in spans] == ["neo4j.read", "neo4j.write"]


def test_without_naip_obs_operations_record_nothing(drivers, monkeypatch):
    monkeypatch.setattr(_base, "_obs_step", None)
    assert nn.Neo4j().write("CREATE (:N)")["nodes_created"] == 2


def test_spans_use_naip_obs_step_when_installed(drivers):
    # The real naip-obs step: with no tracer configured it is a no-op span, and it emits no event.
    from naip.obs import step
    assert _base._obs_step is step
    assert nn.Neo4j().read("RETURN 1") == []


def test_query_shape_masks_literals_collapses_whitespace_and_truncates():
    assert _base.query_shape("MATCH (n)\n  WHERE n.a = 'x' AND n.b = \"it\\\"s\"\nRETURN n") == (
        "MATCH (n) WHERE n.a = '?' AND n.b = '?' RETURN n")
    long = "MATCH (n) RETURN " + ", ".join(f"n.p{i}" for i in range(100))
    shape = _base.query_shape(long)
    assert len(shape) == _base.QUERY_CHARS
    assert shape.endswith("…")


def test_no_web_or_agent_framework_imports():
    import pathlib
    import re

    src = pathlib.Path(_base.__file__).parent
    imports = re.compile(r"^\s*(?:from|import)\s+(fastapi|starlette|langchain\w*|langgraph|llama_index|crewai|"
                         r"autogen|pydantic_ai|anthropic|openai)\b", re.MULTILINE)
    for path in src.glob("*.py"):
        assert not imports.search(path.read_text(encoding="utf-8")), path
