from __future__ import annotations

import logging
from pathlib import Path

import pytest
from kg_schema_fakes import FakeClient

from naip.kg_schema.migrations import (
    RECORD_CONSTRAINT_STATEMENT,
    Migration,
    MigrationModified,
    baseline,
    checksum,
    load_dir,
    migrate,
    status,
)


def write(dir_: Path, name: str, text: str) -> Path:
    path = dir_ / name
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def mdir(tmp_path: Path) -> Path:
    write(tmp_path, "0001_constraints.cypher",
          "// constraints\nCREATE CONSTRAINT a IF NOT EXISTS FOR (n:A) REQUIRE n.id IS UNIQUE;\n")
    write(tmp_path, "0002_backfill.cypher", "MATCH (n:A) SET n.ok = true;\nMATCH (n:B) SET n.ok = true;\n")
    write(tmp_path, "0010_index.cypher", "CREATE INDEX b IF NOT EXISTS FOR (n:B) ON (n.at)")
    write(tmp_path, "README.md", "not a migration")
    write(tmp_path, "seed.cypher", "CREATE (:Seed)")
    return tmp_path


def migration_statements(fake: FakeClient) -> list[str]:
    return [s for s in fake.statements if "NaipSchemaMigration" not in s]


def test_load_dir_orders_by_integer_version_and_ignores_others(mdir: Path):
    migrations = load_dir(mdir)
    assert [(m.version, m.name) for m in migrations] == [(1, "constraints"), (2, "backfill"), (10, "index")]
    assert migrations[0].label == "0001 constraints"
    assert migrations[2].checksum == checksum("CREATE INDEX b IF NOT EXISTS FOR (n:B) ON (n.at)")


def test_load_dir_accepts_any_zero_padding(tmp_path: Path):
    write(tmp_path, "1_one.cypher", "RETURN 1")
    write(tmp_path, "02_two.cypher", "RETURN 2")
    write(tmp_path, "0003_three.cypher", "RETURN 3")
    write(tmp_path, "011_eleven.cypher", "RETURN 11")
    assert [m.version for m in load_dir(str(tmp_path))] == [1, 2, 3, 11]


def test_load_dir_rejects_duplicate_versions(tmp_path: Path):
    write(tmp_path, "01_a.cypher", "RETURN 1")
    write(tmp_path, "001_b.cypher", "RETURN 1")
    with pytest.raises(ValueError, match="both have version 1"):
        load_dir(tmp_path)


def test_checksum_ignores_line_endings():
    assert checksum("RETURN 1;\r\nRETURN 2;\r\n") == checksum("RETURN 1;\nRETURN 2;\n")


def test_migrate_runs_pending_in_order_each_statement_auto_commit(mdir: Path):
    fake = FakeClient()
    ran = migrate(fake, load_dir(mdir))
    assert [m.version for m in ran] == [1, 2, 10]
    assert migration_statements(fake) == [
        "CREATE CONSTRAINT a IF NOT EXISTS FOR (n:A) REQUIRE n.id IS UNIQUE",
        "MATCH (n:A) SET n.ok = true",
        "MATCH (n:B) SET n.ok = true",
        "CREATE INDEX b IF NOT EXISTS FOR (n:B) ON (n.at)",
    ]
    assert fake.statements[1] == RECORD_CONSTRAINT_STATEMENT       # after the status read
    # one record after the last statement of each migration
    creates = [i for i, s in enumerate(fake.statements) if s.startswith("CREATE (m:NaipSchemaMigration")]
    assert [fake.statements[i - 1] for i in creates] == [
        "CREATE CONSTRAINT a IF NOT EXISTS FOR (n:A) REQUIRE n.id IS UNIQUE",
        "MATCH (n:B) SET n.ok = true",
        "CREATE INDEX b IF NOT EXISTS FOR (n:B) ON (n.at)",
    ]
    assert sorted(fake.records) == [1, 2, 10]
    assert fake.records[2]["name"] == "backfill" and fake.records[2]["baseline"] is False


def test_second_migrate_runs_nothing(mdir: Path):
    fake = FakeClient()
    migrate(fake, load_dir(mdir))
    fake.statements.clear()
    assert migrate(fake, load_dir(mdir)) == []
    assert migration_statements(fake) == []
    assert status(fake, load_dir(mdir)).clean


def test_failing_statement_leaves_migration_unrecorded_and_stops(mdir: Path, caplog):
    fake = FakeClient()
    fake.fail_on["MATCH (n:B)"] = RuntimeError("boom")
    with caplog.at_level(logging.ERROR, logger="naip.kg_schema"), pytest.raises(RuntimeError):
        migrate(fake, load_dir(mdir))
    assert sorted(fake.records) == [1]
    assert not any(s.startswith("CREATE INDEX b") for s in fake.statements)
    assert "0002 backfill failed at statement 2 of 2 (RuntimeError)" in caplog.text
    assert "boom" not in caplog.text

    del fake.fail_on["MATCH (n:B)"]
    assert [m.version for m in migrate(fake, load_dir(mdir))] == [2, 10]     # reruns 2 from the start


def test_modified_migration_blocks_until_allowed(mdir: Path):
    fake = FakeClient()
    migrate(fake, load_dir(mdir))
    write(mdir, "0002_backfill.cypher", "MATCH (n:A) SET n.ok = false;\n")
    write(mdir, "0011_more.cypher", "RETURN 11")
    st = status(fake, load_dir(mdir))
    assert [m.version for m in st.modified] == [2] and [m.version for m in st.pending] == [11]
    assert not st.clean

    fake.statements.clear()
    with pytest.raises(MigrationModified, match="0002 backfill"):
        migrate(fake, load_dir(mdir))
    assert migration_statements(fake) == []

    ran = migrate(fake, load_dir(mdir), allow_modified=True)
    assert [m.version for m in ran] == [11]
    assert "MATCH (n:A) SET n.ok = false" not in fake.statements       # not run again
    assert status(fake, load_dir(mdir)).clean                            # new checksum accepted


def test_dry_run_runs_and_records_nothing(mdir: Path):
    fake = FakeClient()
    would = migrate(fake, load_dir(mdir), dry_run=True)
    assert [m.version for m in would] == [1, 2, 10]
    assert fake.records == {}
    assert fake.statements == [("MATCH (m:NaipSchemaMigration) RETURN m.version AS version, m.name AS name, "
                               "m.checksum AS checksum ORDER BY version")]


def test_baseline_records_without_running(tmp_path: Path):
    for v in range(1, 17):
        write(tmp_path, f"{v:03d}_step{v}.cypher", f"MATCH (n:N{v}) SET n.done = true")
    fake = FakeClient()
    recorded = baseline(fake, load_dir(tmp_path), up_to=14)
    assert [m.version for m in recorded] == list(range(1, 15))
    assert migration_statements(fake) == []
    assert all(r["baseline"] is True for r in fake.records.values())
    assert [m.version for m in status(fake, load_dir(tmp_path)).pending] == [15, 16]
    assert [m.version for m in migrate(fake, load_dir(tmp_path))] == [15, 16]
    assert baseline(fake, load_dir(tmp_path), up_to=14) == []        # already recorded


def test_status_reports_unknown_recorded_versions(mdir: Path):
    fake = FakeClient()
    fake.records[99] = {"version": 99, "name": "gone", "checksum": "x"}
    st = status(fake, load_dir(mdir))
    assert st.unknown == [99] and len(st.pending) == 3


def test_python_callable_migrations(mdir: Path):
    seen: list[str] = []

    def backfill_owner(session):
        session.run("MATCH (n:C) SET n.owner = 'x'").consume()
        seen.append("backfill_owner")

    def add_index(session):
        session.run("CREATE INDEX c IF NOT EXISTS FOR (n:C) ON (n.owner)").consume()

    py = [Migration.from_callable(12, "add_index", add_index), Migration.from_callable(3, "backfill_owner",
                                                                                       backfill_owner)]
    fake = FakeClient()
    ran = migrate(fake, load_dir(mdir) + py)
    assert [m.version for m in ran] == [1, 2, 3, 10, 12]
    assert seen == ["backfill_owner"] and fake.records[3]["name"] == "backfill_owner"
    assert migrate(fake, load_dir(mdir) + py) == []

    def backfill_owner(session):
        session.run("MATCH (n:C) SET n.owner = 'y'").consume()

    edited = [py[0], Migration.from_callable(3, "backfill_owner", backfill_owner)]
    assert [m.version for m in status(fake, load_dir(mdir) + edited).modified] == [3]


def test_callable_without_source_falls_back_to_its_name():
    m = Migration.from_callable(1, "builtin", print)
    assert m.checksum == checksum("builtins.print")


def test_duplicate_versions_across_files_and_callables_raise(mdir: Path):
    with pytest.raises(ValueError, match="both have version 2"):
        status(FakeClient(), load_dir(mdir) + [Migration.from_callable(2, "dup", lambda s: None)])


def test_failing_callable_is_logged_and_unrecorded(caplog):
    def broken(session):
        raise KeyError("secret-ish detail")

    fake = FakeClient()
    with caplog.at_level(logging.ERROR, logger="naip.kg_schema"), pytest.raises(KeyError):
        migrate(fake, [Migration.from_callable(1, "broken", broken)])
    assert fake.records == {}
    assert "0001 broken failed (KeyError)" in caplog.text and "secret-ish" not in caplog.text
