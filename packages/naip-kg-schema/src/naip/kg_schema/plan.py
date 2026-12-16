"""Compare a declared ``Schema`` with the live database (``plan``) and create what is missing (``apply``).

Only the standard ``SHOW CONSTRAINTS YIELD *`` / ``SHOW INDEXES YIELD *`` columns and ``db.awaitIndexes`` are
used, so this works on Neo4j-compatible servers as well as Neo4j. Nothing here drops, alters or rebuilds.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from naip.kg_schema._cypher import quote
from naip.kg_schema.objects import (
    CONSTRAINT_TYPES,
    ExistsConstraint,
    FulltextIndex,
    KeyConstraint,
    Schema,
    SchemaObject,
    UniqueConstraint,
    VectorIndex,
)

if TYPE_CHECKING:
    from naip.neo4j import Neo4j

log = logging.getLogger("naip.kg_schema")

# The migration record's own constraint (naip.kg_schema.migrations creates it). Never reported as undeclared.
RECORD_LABEL = "NaipSchemaMigration"
RECORD_CONSTRAINT = "naip_schema_migration_version"

SHOW_CONSTRAINTS = "SHOW CONSTRAINTS YIELD *"
SHOW_INDEXES = "SHOW INDEXES YIELD *"


@dataclass(frozen=True)
class Change:
    """One difference between a declared object and the live one: ``field`` is ``"type"``, ``"entity"``,
    ``"labels"``, ``"properties"``, ``"dimensions"``, ``"similarity"`` or ``"name"`` (same definition under
    another name; ``declared`` and ``live`` are then the two names)."""

    name: str
    field: str
    declared: object
    live: object


@dataclass(frozen=True)
class SchemaPlan:
    missing: list[SchemaObject] = field(default_factory=list)
    present: list[SchemaObject] = field(default_factory=list)
    changed: list[Change] = field(default_factory=list)
    undeclared: list[str] = field(default_factory=list)
    not_online: dict[str, str] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        """Nothing missing, changed or not online. Undeclared objects don't count."""
        return not (self.missing or self.changed or self.not_online)

    @property
    def changed_names(self) -> set[str]:
        return {c.name for c in self.changed}


class SchemaConflict(Exception):
    """Existing data would make a new constraint fail. Carries counts only, never a property value."""

    def __init__(self, constraint: str, label: str, properties: tuple[str, ...], violations: int) -> None:
        self.constraint = constraint
        self.label = label
        self.properties = properties
        self.violations = violations
        super().__init__(
            f"constraint {constraint} on {label}({', '.join(properties)}) would fail: {violations} existing "
            f"entities violate it. Fix the data in a migration first; nothing was created."
        )


class SchemaDrift(Exception):
    """A declared object differs from the live one. ``apply(allow_drift=True)`` reports it and goes on."""

    def __init__(self, changes: list[Change]) -> None:
        self.changes = changes
        detail = "; ".join(f"{c.name} {c.field}: declared {c.declared}, live {c.live}" for c in changes)
        super().__init__(f"{len(changes)} schema difference(s), left as they are: {detail}")


@dataclass(frozen=True)
class _Live:
    name: str
    kind: str                        # unique, key, exists, range, text, fulltext, vector, lookup, point, ...
    entity: str                      # NODE or RELATIONSHIP
    labels: tuple[str, ...]
    properties: tuple[str, ...]
    dimensions: int | None = None
    similarity: str | None = None
    owned: bool = False              # an index that backs a constraint
    state: str = "ONLINE"


def _constraint_kind(type_: str) -> str:
    t = type_.upper()
    if "UNIQUE" in t:
        return "unique"
    if "KEY" in t:
        return "key"
    if "EXISTENCE" in t:
        return "exists"
    return t.lower()


def _strs(value: Any) -> tuple[str, ...]:
    return tuple(str(v) for v in value or ())


def _vector_options(options: Any) -> tuple[int | None, str | None]:
    config = options.get("indexConfig") if isinstance(options, Mapping) else None
    config = config if isinstance(config, Mapping) else {}
    dims = config.get("vector.dimensions")
    sim = config.get("vector.similarity_function")
    return (int(dims) if dims is not None else None, str(sim).lower() if sim is not None else None)


def _live_constraint(row: Mapping[str, Any]) -> _Live:
    return _Live(name=str(row["name"]), kind=_constraint_kind(str(row.get("type") or "")),
                 entity=str(row.get("entityType") or "NODE").upper(),
                 labels=_strs(row.get("labelsOrTypes")), properties=_strs(row.get("properties")))


def _live_index(row: Mapping[str, Any]) -> _Live:
    kind = str(row.get("type") or "").lower()
    dims, sim = _vector_options(row.get("options")) if kind == "vector" else (None, None)
    return _Live(name=str(row["name"]), kind=kind, entity=str(row.get("entityType") or "NODE").upper(),
                 labels=_strs(row.get("labelsOrTypes")), properties=_strs(row.get("properties")),
                 dimensions=dims, similarity=sim, owned=bool(row.get("owningConstraint")),
                 state=str(row.get("state") or "ONLINE").upper())


def _declared_labels(obj: SchemaObject) -> tuple[str, ...]:
    return obj.labels if isinstance(obj, FulltextIndex) else (obj.label,)


def _differences(obj: SchemaObject, live: _Live) -> list[Change]:
    if obj.kind != live.kind:
        return [Change(obj.name, "type", obj.kind, live.kind)]
    changes: list[Change] = []
    entity = "RELATIONSHIP" if obj.rel else "NODE"
    if entity != live.entity:
        changes.append(Change(obj.name, "entity", entity, live.entity))
    labels, live_labels = _declared_labels(obj), live.labels
    if isinstance(obj, FulltextIndex):               # order doesn't matter for a fulltext index
        labels, live_labels = tuple(sorted(labels)), tuple(sorted(live_labels))
    if labels != live_labels:
        changes.append(Change(obj.name, "labels", labels, live_labels))
    props, live_props = obj.properties, live.properties
    if isinstance(obj, FulltextIndex):
        props, live_props = tuple(sorted(props)), tuple(sorted(live_props))
    if props != live_props:
        changes.append(Change(obj.name, "properties", props, live_props))
    if isinstance(obj, VectorIndex):
        if live.dimensions != obj.dimensions:
            changes.append(Change(obj.name, "dimensions", obj.dimensions, live.dimensions))
        if live.similarity != obj.similarity:
            changes.append(Change(obj.name, "similarity", obj.similarity, live.similarity))
    return changes


def read_live(client: Neo4j) -> tuple[list[_Live], list[_Live]]:
    """The live constraints and indexes, from ``SHOW ... YIELD *``."""
    with client.session() as session:
        constraints = [_live_constraint(r) for r in session.run(SHOW_CONSTRAINTS).data()]
        indexes = [_live_index(r) for r in session.run(SHOW_INDEXES).data()]
    return constraints, indexes


def plan(client: Neo4j, schema: Schema) -> SchemaPlan:
    """Sort every declared object into ``missing``, ``present`` or ``changed``. Read-only."""
    constraints, indexes = read_live(client)
    # Indexes that back a constraint and the built-in LOOKUP indexes belong to Neo4j, not to the schema.
    own_indexes = [i for i in indexes if not i.owned and i.kind != "lookup"]
    by_name: dict[str, _Live] = {i.name: i for i in own_indexes}
    by_name.update({c.name: c for c in constraints})
    declared = {obj.name for obj in schema}
    unmatched = [live for name, live in by_name.items() if name not in declared and name != RECORD_CONSTRAINT]

    result = SchemaPlan()
    accounted: set[str] = set()
    for obj in schema:
        live = by_name.get(obj.name)
        if live is not None:
            changes = _differences(obj, live)
            if changes:
                result.changed.extend(changes)
            else:
                result.present.append(obj)
            continue
        twin = next((u for u in unmatched if u.name not in accounted and not _differences(obj, u)), None)
        if twin is not None:
            accounted.add(twin.name)
            result.changed.append(Change(obj.name, "name", obj.name, twin.name))
        else:
            result.missing.append(obj)
    result.undeclared.extend(sorted(u.name for u in unmatched if u.name not in accounted))
    for index in indexes:
        if index.kind != "lookup" and index.state != "ONLINE":
            result.not_online[index.name] = index.state
    return result


def _match(obj: SchemaObject) -> str:
    if obj.rel:
        return f"MATCH ()-[x:{quote(obj.label)}]->()"
    return f"MATCH (x:{quote(obj.label)})"


def preflight_queries(obj: SchemaObject) -> list[str]:
    """Queries that each return one ``violations`` count for a new constraint. They never return values."""
    props = [f"x.{quote(p)}" for p in obj.properties]
    queries: list[str] = []
    if isinstance(obj, (KeyConstraint, ExistsConstraint)):
        queries.append(f"{_match(obj)} WHERE {' OR '.join(f'{p} IS NULL' for p in props)} RETURN count(*) AS violations")
    if isinstance(obj, (UniqueConstraint, KeyConstraint)):
        keys = ", ".join(f"{p} AS k{i}" for i, p in enumerate(props))
        queries.append(f"{_match(obj)} WHERE {' AND '.join(f'{p} IS NOT NULL' for p in props)} "
                       f"WITH {keys}, count(*) AS c WHERE c > 1 RETURN coalesce(sum(c), 0) AS violations")
    return queries


def _violations(session: Any, obj: SchemaObject) -> int:
    total = 0
    for query in preflight_queries(obj):
        row = session.run(query).single()
        if row is not None:
            total += int(row["violations"] or 0)
    return total


def apply(client: Neo4j, schema: Schema, *, allow_drift: bool = False, wait: bool = False,
          timeout_s: int = 300) -> SchemaPlan:
    """Create the ``missing`` objects, after a duplicate/missing-value preflight for each new constraint.

    Raises ``SchemaDrift`` if any declared object differs from the live one (``allow_drift=True`` leaves it alone
    and goes on), and ``SchemaConflict`` before creating anything if existing data would make a new constraint
    fail. Never drops or alters an object. ``wait=True`` calls ``db.awaitIndexes(timeout_s)`` after creating an
    index. Returns the plan it acted on: ``missing`` is what it created.
    """
    current = plan(client, schema)
    if current.changed:
        if not allow_drift:
            raise SchemaDrift(current.changed)
        for change in current.changed:
            log.warning("naip.kg_schema: %s differs (%s); left as it is", change.name, change.field)
    with client.session() as session:
        for obj in current.missing:
            if isinstance(obj, CONSTRAINT_TYPES):
                violations = _violations(session, obj)
                if violations:
                    log.error("naip.kg_schema: constraint %s on %s(%s) has %d violating entities; nothing created",
                              obj.name, obj.label, ", ".join(obj.properties), violations)
                    raise SchemaConflict(obj.name, obj.label, obj.properties, violations)
        created_index = False
        for obj in current.missing:
            session.run(obj.statement()).consume()
            created_index = created_index or not isinstance(obj, CONSTRAINT_TYPES)
            log.info("naip.kg_schema: created %s %s", obj.kind, obj.name)
        if wait and created_index:
            session.run(f"CALL db.awaitIndexes({int(timeout_s)})").consume()
    return current
