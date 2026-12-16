"""A fake naip-neo4j client: records every statement and answers with canned ``SHOW ... YIELD *`` rows.

Named uniquely (not ``conftest``) so tests can import it without colliding with other packages' test helpers.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

# Planted in the fake's answers to preflight queries; it must never reach an exception message or a log line.
SENTINEL = "sentinel-value-7f3a"


class FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []

    def data(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows]

    def single(self) -> dict[str, Any] | None:
        return self.rows[0] if self.rows else None

    def consume(self) -> None:
        return None


class FakeSession:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    def run(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> FakeResult:
        params = {**(parameters or {}), **kwargs}
        self.client.statements.append(query)
        self.client.calls.append((query, params))
        return self.client.respond(query, params)


class FakeClient:
    def __init__(self, constraints: list[dict] | None = None, indexes: list[dict] | None = None) -> None:
        self.constraints = constraints or []
        self.indexes = indexes or []
        self.violations: dict[str, int] = {}       # substring of a preflight query -> count it returns
        self.fail_on: dict[str, Exception] = {}    # substring of a statement -> exception it raises
        self.records: dict[int, dict[str, Any]] = {}
        self.statements: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.sessions = 0

    @contextmanager
    def session(self, **config: Any):
        self.sessions += 1
        yield FakeSession(self)

    def respond(self, query: str, params: dict[str, Any]) -> FakeResult:
        for needle, exc in self.fail_on.items():
            if needle in query:
                raise exc
        if query.startswith("SHOW CONSTRAINTS"):
            return FakeResult(self.constraints)
        if query.startswith("SHOW INDEXES"):
            return FakeResult(self.indexes)
        if "AS violations" in query:
            count = next((n for needle, n in self.violations.items() if needle in query), 0)
            return FakeResult([{"violations": count, "k0": SENTINEL}])
        if query.startswith("MATCH (m:NaipSchemaMigration) RETURN"):
            return FakeResult([self.records[v] for v in sorted(self.records)])
        if query.startswith("CREATE (m:NaipSchemaMigration"):
            if params["version"] in self.records:
                raise RuntimeError("ConstraintValidationFailed")
            self.records[params["version"]] = {k: params[k] for k in ("version", "name", "checksum")} | {
                "baseline": params["baseline"], "duration_ms": params["duration_ms"]}
            return FakeResult()
        if query.startswith("MATCH (m:NaipSchemaMigration {version: $version}) SET"):
            self.records[params["version"]]["checksum"] = params["checksum"]
            return FakeResult()
        return FakeResult()

    def ran(self, prefix: str) -> list[str]:
        return [s for s in self.statements if s.startswith(prefix)]


def constraint_row(name: str, type_: str, labels: list[str], properties: list[str], *,
                   entity: str = "NODE") -> dict[str, Any]:
    """A ``SHOW CONSTRAINTS YIELD *`` row."""
    return {"id": 1, "name": name, "type": type_, "entityType": entity, "labelsOrTypes": labels,
            "properties": properties, "ownedIndex": name, "propertyType": None, "options": {},
            "createStatement": "IGNORED"}


def index_row(name: str, type_: str, labels: list[str] | None, properties: list[str] | None, *,
              entity: str = "NODE", state: str = "ONLINE", owning: str | None = None,
              options: dict | None = None) -> dict[str, Any]:
    """A ``SHOW INDEXES YIELD *`` row."""
    return {"id": 2, "name": name, "state": state, "populationPercent": 100.0, "type": type_,
            "entityType": entity, "labelsOrTypes": labels, "properties": properties,
            "indexProvider": "range-1.0", "owningConstraint": owning, "lastRead": None, "readCount": 0,
            "options": options or {"indexProvider": "range-1.0", "indexConfig": {}},
            "failureMessage": "", "createStatement": "IGNORED"}


def vector_row(name: str, label: str, prop: str, dims: int, sim: str = "COSINE", **kw: Any) -> dict[str, Any]:
    """A vector index row, with dimensions and similarity under ``options.indexConfig`` as ``YIELD *`` gives them."""
    return index_row(name, "VECTOR", [label], [prop], options={
        "indexProvider": "vector-2.0",
        "indexConfig": {"vector.dimensions": dims, "vector.similarity_function": sim}}, **kw)


def default_lookup_indexes() -> list[dict[str, Any]]:
    """The two LOOKUP indexes every database has."""
    return [index_row("index_343aff4e", "LOOKUP", None, None, options={"indexProvider": "token-lookup-1.0"}),
            index_row("index_f7700477", "LOOKUP", None, None, entity="RELATIONSHIP",
                      options={"indexProvider": "token-lookup-1.0"})]
