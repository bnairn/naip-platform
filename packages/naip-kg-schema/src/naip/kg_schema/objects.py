"""Declared schema objects. Each renders to one ``CREATE ... IF NOT EXISTS`` statement with an explicit name."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from naip.kg_schema._cypher import quote

SIMILARITIES = ("cosine", "euclidean")


def _tuple(obj: object, field: str) -> None:
    """Accept a list or a single string for a tuple field, and refuse an empty one."""
    value = getattr(obj, field)
    if isinstance(value, str):
        value = (value,)
    value = tuple(value)
    if not value or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{type(obj).__name__} {getattr(obj, 'name', '')!r}: {field} must be non-empty strings")
    object.__setattr__(obj, field, value)


def _check_name(obj: object) -> None:
    name = obj.name
    if not isinstance(name, str) or not name:
        raise ValueError(f"{type(obj).__name__}: name must be a non-empty string")


def _check_str(obj: object, field: str) -> None:
    value = getattr(obj, field)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{type(obj).__name__} {obj.name!r}: {field} must be a non-empty string")


def _pattern(label: str, rel: bool) -> tuple[str, str]:
    """The ``FOR`` pattern and its variable for one label or relationship type."""
    if rel:
        return f"()-[r:{quote(label)}]-()", "r"
    return f"(n:{quote(label)})", "n"


def _props(var: str, properties: tuple[str, ...], *, parens: bool) -> str:
    rendered = ", ".join(f"{var}.{quote(p)}" for p in properties)
    return f"({rendered})" if parens or len(properties) > 1 else rendered


@dataclass(frozen=True)
class UniqueConstraint:
    """``REQUIRE n.p IS UNIQUE`` (``(n.a, n.b)`` when composite). ``rel=True``: a relationship type."""

    name: str
    label: str
    properties: tuple[str, ...]
    rel: bool = False
    kind = "unique"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _tuple(self, "properties")

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        return (f"CREATE CONSTRAINT {quote(self.name)} IF NOT EXISTS FOR {pattern} "
                f"REQUIRE {_props(var, self.properties, parens=False)} IS UNIQUE")


@dataclass(frozen=True)
class KeyConstraint:
    """``IS NODE KEY`` / ``IS RELATIONSHIP KEY``: every property present and the combination unique.

    Needs Neo4j Enterprise or Aura.
    """

    name: str
    label: str
    properties: tuple[str, ...]
    rel: bool = False
    kind = "key"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _tuple(self, "properties")

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        key = "RELATIONSHIP KEY" if self.rel else "NODE KEY"
        return (f"CREATE CONSTRAINT {quote(self.name)} IF NOT EXISTS FOR {pattern} "
                f"REQUIRE {_props(var, self.properties, parens=False)} IS {key}")


@dataclass(frozen=True)
class ExistsConstraint:
    """``REQUIRE n.p IS NOT NULL`` on one property. Needs Neo4j Enterprise or Aura."""

    name: str
    label: str
    property: str
    rel: bool = False
    kind = "exists"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _check_str(self, "property")

    @property
    def properties(self) -> tuple[str, ...]:
        return (self.property,)

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        return (f"CREATE CONSTRAINT {quote(self.name)} IF NOT EXISTS FOR {pattern} "
                f"REQUIRE {var}.{quote(self.property)} IS NOT NULL")


@dataclass(frozen=True)
class RangeIndex:
    """The default index type: ``CREATE INDEX ... ON (n.a, n.b)``."""

    name: str
    label: str
    properties: tuple[str, ...]
    rel: bool = False
    kind = "range"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _tuple(self, "properties")

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        return (f"CREATE INDEX {quote(self.name)} IF NOT EXISTS FOR {pattern} "
                f"ON {_props(var, self.properties, parens=True)}")


@dataclass(frozen=True)
class TextIndex:
    """``CREATE TEXT INDEX`` on one string property."""

    name: str
    label: str
    property: str
    rel: bool = False
    kind = "text"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _check_str(self, "property")

    @property
    def properties(self) -> tuple[str, ...]:
        return (self.property,)

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        return f"CREATE TEXT INDEX {quote(self.name)} IF NOT EXISTS FOR {pattern} ON ({var}.{quote(self.property)})"


@dataclass(frozen=True)
class FulltextIndex:
    """``CREATE FULLTEXT INDEX ... FOR (n:A|B) ON EACH [n.p, n.q]``."""

    name: str
    labels: tuple[str, ...]
    properties: tuple[str, ...]
    rel: bool = False
    kind = "fulltext"

    def __post_init__(self) -> None:
        _check_name(self)
        _tuple(self, "labels")
        _tuple(self, "properties")

    def statement(self) -> str:
        labels = "|".join(quote(label) for label in self.labels)
        pattern, var = (f"()-[r:{labels}]-()", "r") if self.rel else (f"(n:{labels})", "n")
        props = ", ".join(f"{var}.{quote(p)}" for p in self.properties)
        return f"CREATE FULLTEXT INDEX {quote(self.name)} IF NOT EXISTS FOR {pattern} ON EACH [{props}]"


@dataclass(frozen=True)
class VectorIndex:
    """``CREATE VECTOR INDEX`` with its dimensions and similarity function in ``OPTIONS``.

    Pass the app's embedding setting as ``dimensions`` rather than a literal, so ``plan()`` reports a live index
    whose dimension no longer matches the embedding model.
    """

    name: str
    label: str
    property: str
    dimensions: int
    similarity: Literal["cosine", "euclidean"] = "cosine"
    rel: bool = False
    kind = "vector"

    def __post_init__(self) -> None:
        _check_name(self)
        _check_str(self, "label")
        _check_str(self, "property")
        if isinstance(self.dimensions, bool) or not isinstance(self.dimensions, int) or self.dimensions < 1:
            raise ValueError(f"VectorIndex {self.name!r}: dimensions must be a positive integer")
        if self.similarity not in SIMILARITIES:
            raise ValueError(f"VectorIndex {self.name!r}: similarity must be one of {', '.join(SIMILARITIES)}")

    @property
    def properties(self) -> tuple[str, ...]:
        return (self.property,)

    def statement(self) -> str:
        pattern, var = _pattern(self.label, self.rel)
        return (f"CREATE VECTOR INDEX {quote(self.name)} IF NOT EXISTS FOR {pattern} ON ({var}.{quote(self.property)}) "
                f"OPTIONS {{indexConfig: {{`vector.dimensions`: {self.dimensions}, "
                f"`vector.similarity_function`: '{self.similarity}'}}}}")


SchemaObject = UniqueConstraint | KeyConstraint | ExistsConstraint | RangeIndex | TextIndex | FulltextIndex | VectorIndex
CONSTRAINT_TYPES = (UniqueConstraint, KeyConstraint, ExistsConstraint)
INDEX_TYPES = (RangeIndex, TextIndex, FulltextIndex, VectorIndex)


class Schema:
    """The declared constraints and indexes of one database, in the order they are created."""

    def __init__(self, objects: Iterable[SchemaObject]) -> None:
        self.objects: tuple[SchemaObject, ...] = tuple(objects)
        seen: set[str] = set()
        for obj in self.objects:
            if not isinstance(obj, CONSTRAINT_TYPES + INDEX_TYPES):
                raise TypeError(f"Schema: {type(obj).__name__} is not a schema object")
            if obj.name in seen:
                raise ValueError(f"Schema: two objects are named {obj.name!r}")
            seen.add(obj.name)

    def __iter__(self) -> Iterator[SchemaObject]:
        return iter(self.objects)

    def __len__(self) -> int:
        return len(self.objects)

    def __repr__(self) -> str:
        return f"Schema({len(self.objects)} objects)"

    def statements(self) -> list[str]:
        """One ``CREATE ... IF NOT EXISTS`` per object, in declared order."""
        return [obj.statement() for obj in self.objects]
