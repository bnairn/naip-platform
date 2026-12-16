"""Against a real Neo4j (5.18 or later, for relationship and vector indexes). Skipped unless NEO4J_URI is set.

It creates and drops its own constraints and indexes (names prefixed ``naip_kgs_it_``) and **deletes every
``NaipSchemaMigration`` node** to test a fresh baseline, so point it at a scratch database, never at an app's.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

from naip.kg_schema import Change, RangeIndex, Schema, UniqueConstraint, VectorIndex, apply, plan
from naip.kg_schema.migrations import baseline, load_dir, migrate, status

pytestmark = pytest.mark.skipif(not os.environ.get("NEO4J_URI"), reason="NEO4J_URI is not set")


def test_apply_plan_and_migrations(tmp_path: Path):
    from naip.neo4j import Neo4j

    tag = uuid.uuid4().hex[:8]
    label = f"NaipKgsIt{tag}"
    p = f"naip_kgs_it_{tag}"
    schema = Schema([UniqueConstraint(f"{p}_id", label, ("id",)), RangeIndex(f"{p}_at", label, ("at",)),
                     VectorIndex(f"{p}_vec", label, "embedding", dimensions=8)])
    with Neo4j() as client:
        def cleanup() -> None:
            with client.session() as s:
                for name in (f"{p}_id", "naip_schema_migration_version"):
                    s.run(f"DROP CONSTRAINT {name} IF EXISTS").consume()
                for name in (f"{p}_at", f"{p}_vec", f"{p}_m1", f"{p}_m3"):
                    s.run(f"DROP INDEX {name} IF EXISTS").consume()
                s.run(f"MATCH (n:{label}) DETACH DELETE n").consume()
                s.run("MATCH (m:NaipSchemaMigration) DETACH DELETE m").consume()

        cleanup()
        try:
            apply(client, schema, wait=True, timeout_s=120)
            assert plan(client, schema).clean

            changed = Schema([*schema.objects[:2], VectorIndex(f"{p}_vec", label, "embedding", dimensions=16)])
            assert Change(f"{p}_vec", "dimensions", 16, 8) in plan(client, changed).changed

            (tmp_path / "0001_index.cypher").write_text(
                f"CREATE INDEX {p}_m1 IF NOT EXISTS FOR (n:{label}) ON (n.m1);", encoding="utf-8")
            (tmp_path / "0002_data.cypher").write_text(
                f"// data\nMERGE (n:{label} {{id: 'm2'}}) SET n.at = 2;", encoding="utf-8")
            assert [m.version for m in migrate(client, load_dir(tmp_path))] == [1, 2]
            (tmp_path / "0003_more.cypher").write_text(
                f"CREATE INDEX {p}_m3 IF NOT EXISTS FOR (n:{label}) ON (n.m3)", encoding="utf-8")
            assert [m.version for m in migrate(client, load_dir(tmp_path))] == [3]
            assert status(client, load_dir(tmp_path)).clean

            with client.session() as s:
                s.run("MATCH (m:NaipSchemaMigration) DETACH DELETE m").consume()
            assert [m.version for m in baseline(client, load_dir(tmp_path), up_to=3)] == [1, 2, 3]
            assert status(client, load_dir(tmp_path)).clean
        finally:
            cleanup()
