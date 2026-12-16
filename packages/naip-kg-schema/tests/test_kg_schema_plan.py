from __future__ import annotations

import logging

import pytest
from kg_schema_fakes import SENTINEL, FakeClient, constraint_row, default_lookup_indexes, index_row, vector_row

from naip.kg_schema import (
    Change,
    ExistsConstraint,
    FulltextIndex,
    KeyConstraint,
    RangeIndex,
    Schema,
    SchemaConflict,
    SchemaDrift,
    TextIndex,
    UniqueConstraint,
    VectorIndex,
    apply,
    plan,
)
from naip.kg_schema.plan import preflight_queries

ITEM_ID = UniqueConstraint("item_id", "Item", ("id",))
ITEM_OWNER = RangeIndex("item_owner", "Item", ("owner",))
ITEM_VEC = VectorIndex("item_vec", "Item", "embedding", dimensions=1024)


def live_item_id() -> list[dict]:
    """A uniqueness constraint as Neo4j shows it: the constraint, plus its backing index in SHOW INDEXES."""
    return [constraint_row("item_id", "UNIQUENESS", ["Item"], ["id"])]


def backing_index(name: str = "item_id") -> dict:
    return index_row(name, "RANGE", ["Item"], ["id"], owning=name)


def test_plan_sorts_missing_present_changed():
    fake = FakeClient(constraints=live_item_id(),
                      indexes=[backing_index(), vector_row("item_vec", "Item", "embedding", 1536),
                               *default_lookup_indexes()])
    p = plan(fake, Schema([ITEM_ID, ITEM_OWNER, ITEM_VEC]))
    assert p.present == [ITEM_ID]
    assert p.missing == [ITEM_OWNER]
    assert p.changed == [Change("item_vec", "dimensions", 1024, 1536)]
    assert p.undeclared == [] and p.not_online == {}
    assert not p.clean
    assert fake.statements == ["SHOW CONSTRAINTS YIELD *", "SHOW INDEXES YIELD *"]


def test_plan_is_clean_when_everything_matches():
    fake = FakeClient(constraints=live_item_id(),
                      indexes=[backing_index(), index_row("item_owner", "RANGE", ["Item"], ["owner"]),
                               vector_row("item_vec", "Item", "embedding", 1024, "cosine")])
    p = plan(fake, Schema([ITEM_ID, ITEM_OWNER, ITEM_VEC]))
    assert p.clean and len(p.present) == 3


def test_similarity_and_property_changes():
    fake = FakeClient(indexes=[vector_row("item_vec", "Item", "embedding", 1024, "EUCLIDEAN"),
                               index_row("item_owner", "RANGE", ["Item"], ["owner", "at"])])
    p = plan(fake, Schema([ITEM_ID, ITEM_OWNER, ITEM_VEC]))
    assert Change("item_vec", "similarity", "cosine", "euclidean") in p.changed
    assert Change("item_owner", "properties", ("owner",), ("owner", "at")) in p.changed


def test_type_label_and_entity_changes():
    fake = FakeClient(
        constraints=[constraint_row("item_id", "NODE_KEY", ["Item"], ["id"]),
                     constraint_row("link_id", "RELATIONSHIP_UNIQUENESS", ["LINKS"], ["id"], entity="RELATIONSHIP")],
        indexes=[index_row("item_owner", "RANGE", ["Thing"], ["owner"]),
                 index_row("item_title", "TEXT", ["Item"], ["title"], entity="RELATIONSHIP")])
    schema = Schema([ITEM_ID, ITEM_OWNER, TextIndex("item_title", "Item", "title"),
                     UniqueConstraint("link_id", "LINKS", ("id",), rel=True)])
    p = plan(fake, schema)
    assert Change("item_id", "type", "unique", "key") in p.changed
    assert Change("item_owner", "labels", ("Item",), ("Thing",)) in p.changed
    assert Change("item_title", "entity", "NODE", "RELATIONSHIP") in p.changed
    assert p.present == [schema.objects[3]]


def test_constraint_type_names_across_versions():
    fake = FakeClient(constraints=[
        constraint_row("a", "NODE_PROPERTY_UNIQUENESS", ["A"], ["id"]),
        constraint_row("b", "NODE_PROPERTY_EXISTENCE", ["B"], ["p"]),
        constraint_row("c", "RELATIONSHIP_KEY", ["C"], ["id"], entity="RELATIONSHIP"),
        constraint_row("d", "NODE_PROPERTY_TYPE", ["D"], ["p"]),
    ])
    schema = Schema([UniqueConstraint("a", "A", ("id",)), ExistsConstraint("b", "B", "p"),
                     KeyConstraint("c", "C", ("id",), rel=True)])
    p = plan(fake, schema)
    assert p.present == list(schema.objects)
    assert p.undeclared == ["d"]


def test_fulltext_label_and_property_order_is_ignored():
    fake = FakeClient(indexes=[index_row("ft", "FULLTEXT", ["B", "A"], ["body", "title"])])
    assert plan(fake, Schema([FulltextIndex("ft", ("A", "B"), ("title", "body"))])).clean


def test_undeclared_leaves_out_backing_lookup_and_record_indexes():
    fake = FakeClient(
        constraints=[constraint_row("naip_schema_migration_version", "UNIQUENESS", ["NaipSchemaMigration"],
                                    ["version"]),
                     constraint_row("legacy_unique", "UNIQUENESS", ["Old"], ["id"])],
        indexes=[backing_index("naip_schema_migration_version"), backing_index("legacy_unique"),
                 index_row("legacy_index", "RANGE", ["Old"], ["at"]), *default_lookup_indexes()])
    p = plan(fake, Schema([]))
    assert p.undeclared == ["legacy_index", "legacy_unique"]
    assert p.clean


def test_failed_and_populating_indexes_are_not_online():
    fake = FakeClient(constraints=live_item_id(),
                      indexes=[backing_index(), vector_row("item_vec", "Item", "embedding", 1024, state="FAILED"),
                               index_row("other", "RANGE", ["X"], ["y"], state="POPULATING")])
    p = plan(fake, Schema([ITEM_ID, ITEM_VEC]))
    assert p.not_online == {"item_vec": "FAILED", "other": "POPULATING"}
    assert not p.missing and not p.changed and not p.clean


def test_same_definition_under_another_name_is_a_name_change():
    fake = FakeClient(indexes=[index_row("index_abc123", "RANGE", ["Item"], ["owner"]),
                               vector_row("old_vec_name", "Item", "embedding", 1024)])
    p = plan(fake, Schema([ITEM_OWNER, ITEM_VEC]))
    assert p.missing == []
    assert p.changed == [Change("item_owner", "name", "item_owner", "index_abc123"),
                         Change("item_vec", "name", "item_vec", "old_vec_name")]
    assert p.undeclared == []

    fake.statements.clear()
    apply(fake, Schema([ITEM_OWNER, ITEM_VEC, ITEM_ID]), allow_drift=True)
    assert fake.ran("CREATE") == [ITEM_ID.statement()]


def test_a_different_definition_is_not_matched_by_name():
    fake = FakeClient(indexes=[vector_row("old_vec", "Item", "embedding", 1536)])
    p = plan(fake, Schema([ITEM_VEC]))
    assert p.missing == [ITEM_VEC] and p.undeclared == ["old_vec"]


def test_apply_creates_only_missing_and_never_drops():
    fake = FakeClient(constraints=live_item_id(), indexes=[backing_index()])
    result = apply(fake, Schema([ITEM_ID, ITEM_OWNER, ITEM_VEC]))
    assert fake.ran("CREATE") == [ITEM_OWNER.statement(), ITEM_VEC.statement()]
    assert result.missing == [ITEM_OWNER, ITEM_VEC]
    assert not any("DROP" in s.upper() for s in fake.statements)
    assert not fake.ran("CALL db.awaitIndexes")


def test_apply_raises_drift_and_creates_nothing():
    fake = FakeClient(indexes=[vector_row("item_vec", "Item", "embedding", 1536)])
    with pytest.raises(SchemaDrift) as info:
        apply(fake, Schema([ITEM_OWNER, ITEM_VEC]))
    assert info.value.changes == [Change("item_vec", "dimensions", 1024, 1536)]
    assert "item_vec dimensions: declared 1024, live 1536" in str(info.value)
    assert fake.ran("CREATE") == []


def test_apply_allow_drift_creates_missing_and_leaves_changed(caplog):
    fake = FakeClient(indexes=[vector_row("item_vec", "Item", "embedding", 1536)])
    with caplog.at_level(logging.WARNING, logger="naip.kg_schema"):
        result = apply(fake, Schema([ITEM_OWNER, ITEM_VEC]), allow_drift=True)
    assert fake.ran("CREATE") == [ITEM_OWNER.statement()]
    assert result.changed_names == {"item_vec"}
    assert "item_vec differs (dimensions)" in caplog.text
    assert not any("DROP" in s.upper() for s in fake.statements)


def test_preflight_conflict_raises_before_any_create(caplog):
    fake = FakeClient()
    fake.violations["MATCH (x:Item)"] = 3
    schema = Schema([ITEM_OWNER, ITEM_ID])
    with caplog.at_level(logging.DEBUG, logger="naip.kg_schema"), pytest.raises(SchemaConflict) as info:
        apply(fake, schema)
    exc = info.value
    assert (exc.constraint, exc.label, exc.properties, exc.violations) == ("item_id", "Item", ("id",), 3)
    assert fake.ran("CREATE") == []
    assert SENTINEL not in str(exc) and SENTINEL not in caplog.text
    assert "item_id" in caplog.text and "3" in caplog.text


def test_preflight_passes_when_no_violations():
    fake = FakeClient()
    apply(fake, Schema([ITEM_ID, KeyConstraint("k", "K", ("a", "b")), ExistsConstraint("e", "E", "p")]))
    assert len(fake.ran("CREATE")) == 3
    assert len([s for s in fake.statements if "AS violations" in s]) == 4    # unique 1, key 2, exists 1


def test_preflight_queries():
    assert preflight_queries(ITEM_ID) == [
        ("MATCH (x:Item) WHERE x.id IS NOT NULL WITH x.id AS k0, count(*) AS c WHERE c > 1 "
        "RETURN coalesce(sum(c), 0) AS violations")]
    assert preflight_queries(UniqueConstraint("u", "Item", ("a", "b"))) == [
        ("MATCH (x:Item) WHERE x.a IS NOT NULL AND x.b IS NOT NULL WITH x.a AS k0, x.b AS k1, count(*) AS c "
        "WHERE c > 1 RETURN coalesce(sum(c), 0) AS violations")]
    assert preflight_queries(UniqueConstraint("r", "LINKS", ("id",), rel=True)) == [
        ("MATCH ()-[x:LINKS]->() WHERE x.id IS NOT NULL WITH x.id AS k0, count(*) AS c WHERE c > 1 "
        "RETURN coalesce(sum(c), 0) AS violations")]
    assert preflight_queries(KeyConstraint("k", "Item", ("a", "b"))) == [
        "MATCH (x:Item) WHERE x.a IS NULL OR x.b IS NULL RETURN count(*) AS violations",
        ("MATCH (x:Item) WHERE x.a IS NOT NULL AND x.b IS NOT NULL WITH x.a AS k0, x.b AS k1, count(*) AS c "
        "WHERE c > 1 RETURN coalesce(sum(c), 0) AS violations")]
    assert preflight_queries(ExistsConstraint("e", "LINKS", "since", rel=True)) == [
        "MATCH ()-[x:LINKS]->() WHERE x.since IS NULL RETURN count(*) AS violations"]
    assert preflight_queries(ITEM_OWNER) == []


def test_relationship_conflict():
    fake = FakeClient()
    fake.violations["MATCH ()-[x:LINKS]->()"] = 2
    with pytest.raises(SchemaConflict) as info:
        apply(fake, Schema([UniqueConstraint("r", "LINKS", ("id",), rel=True)]))
    assert info.value.violations == 2 and fake.ran("CREATE") == []


def test_wait_calls_await_indexes_only_after_creating_an_index():
    fake = FakeClient()
    apply(fake, Schema([ITEM_ID, ITEM_VEC]), wait=True, timeout_s=120)
    assert fake.statements[-1] == "CALL db.awaitIndexes(120)"

    fake = FakeClient(indexes=[vector_row("item_vec", "Item", "embedding", 1024)])
    apply(fake, Schema([ITEM_VEC]), wait=True)
    assert not fake.ran("CALL")

    fake = FakeClient()
    apply(fake, Schema([ITEM_ID]), wait=True)     # a constraint's backing index is built when it is created
    assert not fake.ran("CALL")


def test_vector_index_without_options_reads_as_unknown_dimensions():
    fake = FakeClient(indexes=[index_row("item_vec", "VECTOR", ["Item"], ["embedding"], options={})])
    p = plan(fake, Schema([ITEM_VEC]))
    assert Change("item_vec", "dimensions", 1024, None) in p.changed
