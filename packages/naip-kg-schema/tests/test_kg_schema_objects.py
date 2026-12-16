from __future__ import annotations

import ast
from pathlib import Path

import pytest

from naip.kg_schema import (
    ExistsConstraint,
    FulltextIndex,
    KeyConstraint,
    RangeIndex,
    Schema,
    TextIndex,
    UniqueConstraint,
    VectorIndex,
)

SNAPSHOTS = [
    (UniqueConstraint("item_id", "Item", ("id",)),
     "CREATE CONSTRAINT item_id IF NOT EXISTS FOR (n:Item) REQUIRE n.id IS UNIQUE"),
    (UniqueConstraint("item_ab", "Item", ("a", "b")),
     "CREATE CONSTRAINT item_ab IF NOT EXISTS FOR (n:Item) REQUIRE (n.a, n.b) IS UNIQUE"),
    (UniqueConstraint("link_id", "LINKS", ("id",), rel=True),
     "CREATE CONSTRAINT link_id IF NOT EXISTS FOR ()-[r:LINKS]-() REQUIRE r.id IS UNIQUE"),
    (KeyConstraint("item_key", "Item", ("id",)),
     "CREATE CONSTRAINT item_key IF NOT EXISTS FOR (n:Item) REQUIRE n.id IS NODE KEY"),
    (KeyConstraint("item_key2", "Item", ("a", "b")),
     "CREATE CONSTRAINT item_key2 IF NOT EXISTS FOR (n:Item) REQUIRE (n.a, n.b) IS NODE KEY"),
    (KeyConstraint("link_key", "LINKS", ("id",), rel=True),
     "CREATE CONSTRAINT link_key IF NOT EXISTS FOR ()-[r:LINKS]-() REQUIRE r.id IS RELATIONSHIP KEY"),
    (ExistsConstraint("item_name", "Item", "name"),
     "CREATE CONSTRAINT item_name IF NOT EXISTS FOR (n:Item) REQUIRE n.name IS NOT NULL"),
    (ExistsConstraint("link_since", "LINKS", "since", rel=True),
     "CREATE CONSTRAINT link_since IF NOT EXISTS FOR ()-[r:LINKS]-() REQUIRE r.since IS NOT NULL"),
    (RangeIndex("item_owner", "Item", ("owner",)),
     "CREATE INDEX item_owner IF NOT EXISTS FOR (n:Item) ON (n.owner)"),
    (RangeIndex("item_owner_at", "Item", ("owner", "at")),
     "CREATE INDEX item_owner_at IF NOT EXISTS FOR (n:Item) ON (n.owner, n.at)"),
    (RangeIndex("link_at", "LINKS", ("at",), rel=True),
     "CREATE INDEX link_at IF NOT EXISTS FOR ()-[r:LINKS]-() ON (r.at)"),
    (TextIndex("item_title", "Item", "title"),
     "CREATE TEXT INDEX item_title IF NOT EXISTS FOR (n:Item) ON (n.title)"),
    (TextIndex("link_note", "LINKS", "note", rel=True),
     "CREATE TEXT INDEX link_note IF NOT EXISTS FOR ()-[r:LINKS]-() ON (r.note)"),
    (FulltextIndex("item_text", ("Item", "Other"), ("title", "body")),
     "CREATE FULLTEXT INDEX item_text IF NOT EXISTS FOR (n:Item|Other) ON EACH [n.title, n.body]"),
    (FulltextIndex("link_text", ("LINKS",), ("note",), rel=True),
     "CREATE FULLTEXT INDEX link_text IF NOT EXISTS FOR ()-[r:LINKS]-() ON EACH [r.note]"),
    (VectorIndex("item_vec", "Item", "embedding", dimensions=1024),
     ("CREATE VECTOR INDEX item_vec IF NOT EXISTS FOR (n:Item) ON (n.embedding) OPTIONS {indexConfig: "
     "{`vector.dimensions`: 1024, `vector.similarity_function`: 'cosine'}}")),
    (VectorIndex("link_vec", "LINKS", "embedding", dimensions=8, similarity="euclidean", rel=True),
     ("CREATE VECTOR INDEX link_vec IF NOT EXISTS FOR ()-[r:LINKS]-() ON (r.embedding) OPTIONS {indexConfig: "
     "{`vector.dimensions`: 8, `vector.similarity_function`: 'euclidean'}}")),
]


@pytest.mark.parametrize(("obj", "expected"), SNAPSHOTS, ids=[o.name for o, _ in SNAPSHOTS])
def test_statement_snapshots(obj, expected):
    assert obj.statement() == expected


def test_odd_identifiers_are_backtick_quoted():
    obj = UniqueConstraint("odd name", "My Label", ("we`ird",))
    assert obj.statement() == ("CREATE CONSTRAINT `odd name` IF NOT EXISTS FOR (n:`My Label`) "
                               "REQUIRE n.`we``ird` IS UNIQUE")


def test_lists_and_single_strings_become_tuples():
    assert RangeIndex("i", "L", ["a", "b"]).properties == ("a", "b")
    assert UniqueConstraint("u", "L", "id").properties == ("id",)
    assert FulltextIndex("f", ["A"], ["p"]).labels == ("A",)
    assert ExistsConstraint("e", "L", "p").properties == ("p",)
    assert TextIndex("t", "L", "p").properties == ("p",)
    assert VectorIndex("v", "L", "p", 3).properties == ("p",)


@pytest.mark.parametrize("make", [
    lambda: UniqueConstraint("", "L", ("id",)),
    lambda: UniqueConstraint("u", "", ("id",)),
    lambda: UniqueConstraint("u", "L", ()),
    lambda: RangeIndex("i", "L", ("",)),
    lambda: ExistsConstraint("e", "L", ""),
    lambda: FulltextIndex("f", (), ("p",)),
    lambda: VectorIndex("v", "L", "p", 0),
    lambda: VectorIndex("v", "L", "p", True),
    lambda: VectorIndex("v", "L", "p", 3, similarity="dot"),
])
def test_invalid_objects_raise(make):
    with pytest.raises(ValueError):
        make()


def test_schema_rejects_duplicate_names_and_non_objects():
    with pytest.raises(ValueError, match="two objects are named 'x'"):
        Schema([UniqueConstraint("x", "A", ("id",)), RangeIndex("x", "B", ("id",))])
    with pytest.raises(TypeError):
        Schema(["CREATE INDEX ..."])


def test_schema_statements_in_declared_order():
    schema = Schema([RangeIndex("b", "B", ("p",)), UniqueConstraint("a", "A", ("id",))])
    assert [line.split()[2] for line in schema.statements()] == ["b", "a"]
    assert len(schema) == 2 and [o.name for o in schema] == ["b", "a"] and "2 objects" in repr(schema)


def test_objects_are_frozen():
    obj = RangeIndex("i", "L", ("p",))
    with pytest.raises(AttributeError):
        obj.name = "j"


def test_no_web_or_agent_framework_imports():
    src = Path(__file__).resolve().parents[1] / "src"
    forbidden = {"fastapi", "starlette", "langchain", "langgraph", "llama_index", "crewai", "autogen"}
    for path in src.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            for name in names:
                assert name.split(".")[0] not in forbidden, f"{path.name} imports {name}"
