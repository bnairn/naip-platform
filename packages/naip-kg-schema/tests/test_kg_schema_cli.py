from __future__ import annotations

import runpy
import sys
import types
from pathlib import Path

import pytest
from kg_schema_fakes import SENTINEL, FakeClient, constraint_row, index_row, vector_row

from naip.kg_schema import RangeIndex, Schema, UniqueConstraint, VectorIndex, cli

SCHEMA = Schema([UniqueConstraint("item_id", "Item", ("id",)), RangeIndex("item_owner", "Item", ("owner",)),
                 VectorIndex("item_vec", "Item", "embedding", dimensions=1024)])


@pytest.fixture
def fake(monkeypatch) -> FakeClient:
    client = FakeClient()
    closed: list[bool] = []
    monkeypatch.setattr(cli, "get_client", lambda: client)
    monkeypatch.setattr(cli, "close_client", lambda: closed.append(True))
    client.closed = closed
    module = types.ModuleType("kg_schema_cli_app")
    module.SCHEMA = SCHEMA
    module.NOT_A_SCHEMA = [1]
    monkeypatch.setitem(sys.modules, "kg_schema_cli_app", module)
    return client


@pytest.fixture
def mdir(tmp_path: Path) -> Path:
    (tmp_path / "0001_a.cypher").write_text("CREATE INDEX a IF NOT EXISTS FOR (n:A) ON (n.x);", encoding="utf-8")
    (tmp_path / "0002_b.cypher").write_text("MATCH (n:A) SET n.y = 1;", encoding="utf-8")
    return tmp_path


def run_cli(argv: list[str], capsys) -> tuple[int, str]:
    code = cli.main(argv)
    return code, capsys.readouterr().out


def clean_live(fake: FakeClient) -> None:
    fake.constraints = [constraint_row("item_id", "UNIQUENESS", ["Item"], ["id"])]
    fake.indexes = [index_row("item_id", "RANGE", ["Item"], ["id"], owning="item_id"),
                    index_row("item_owner", "RANGE", ["Item"], ["owner"]),
                    vector_row("item_vec", "Item", "embedding", 1024)]


def test_plan_exit_codes(fake, capsys):
    code, out = run_cli(["plan", "--schema", "kg_schema_cli_app:SCHEMA"], capsys)
    assert code == 1 and "missing     item_owner (range)" in out and "0 present, 3 missing" in out
    clean_live(fake)
    code, out = run_cli(["plan", "--schema", "kg_schema_cli_app:SCHEMA"], capsys)
    assert code == 0 and "3 present, 0 missing, 0 changed, 0 not online, 0 undeclared" in out
    assert fake.closed


def test_plan_reports_drift_failed_and_undeclared(fake, capsys):
    clean_live(fake)
    fake.indexes[2] = vector_row("item_vec", "Item", "embedding", 1536, state="FAILED")
    fake.indexes.append(index_row("legacy", "RANGE", ["Old"], ["x"]))
    code, out = run_cli(["plan", "--schema", "kg_schema_cli_app:SCHEMA"], capsys)
    assert code == 1
    assert "changed     item_vec: dimensions declared 1024, live 1536" in out
    assert "not online  item_vec (FAILED)" in out and "undeclared  legacy" in out


def test_apply_prints_names_and_handles_drift(fake, capsys):
    code, out = run_cli(["apply", "--schema", "kg_schema_cli_app:SCHEMA", "--wait", "--timeout", "60"], capsys)
    assert code == 0
    assert out.splitlines() == ["created   item_id (unique)", "created   item_owner (range)",
                                "created   item_vec (vector)", "3 created"]
    assert fake.statements[-1] == "CALL db.awaitIndexes(60)"

    clean_live(fake)
    fake.indexes[2] = vector_row("item_vec", "Item", "embedding", 1536)
    code, out = run_cli(["apply", "--schema", "kg_schema_cli_app:SCHEMA"], capsys)
    assert code == 1 and out.startswith("error: 1 schema difference(s)")
    code, out = run_cli(["apply", "--schema", "kg_schema_cli_app:SCHEMA", "--allow-drift"], capsys)
    assert code == 0 and "left      item_vec: dimensions declared 1024, live 1536" in out and "0 created" in out


def test_apply_conflict_exits_1(fake, capsys):
    fake.violations["MATCH (x:Item)"] = 3
    code, out = run_cli(["apply", "--schema", "kg_schema_cli_app:SCHEMA"], capsys)
    assert code == 1 and "constraint item_id on Item(id) would fail: 3" in out


def test_driver_error_prints_type_and_code_only(fake, mdir, capsys):
    from neo4j.exceptions import ConstraintError

    class DuplicateError(ConstraintError):
        code = "Neo.ClientError.Schema.ConstraintValidationFailed"

    fake.fail_on["SET n.y"] = DuplicateError(f"Node(1) already exists with id = '{SENTINEL}'")
    code = cli.main(["migrate", "--migrations", str(mdir)])
    captured = capsys.readouterr()
    assert code == 1 and fake.closed
    assert captured.err.strip() == "error: DuplicateError (Neo.ClientError.Schema.ConstraintValidationFailed)"
    assert SENTINEL not in captured.out + captured.err


def test_bad_schema_spec(fake):
    with pytest.raises(SystemExit, match="module:attribute"):
        cli.main(["plan", "--schema", "kg_schema_cli_app"])
    with pytest.raises(SystemExit, match="not a naip.kg_schema.Schema"):
        cli.main(["plan", "--schema", "kg_schema_cli_app:NOT_A_SCHEMA"])


def test_status_migrate_baseline(fake, mdir, capsys):
    code, out = run_cli(["status", "--migrations", str(mdir)], capsys)
    assert code == 1 and "pending   0001 a" in out and "0 applied, 2 pending, 0 modified" in out

    code, out = run_cli(["migrate", "--migrations", str(mdir), "--dry-run"], capsys)
    assert code == 0 and "would run  0001 a" in out and fake.records == {}

    code, out = run_cli(["baseline", "--migrations", str(mdir), "--up-to", "1"], capsys)
    assert code == 0 and out.splitlines() == ["recorded  0001 a", "1 migration(s) recorded as applied"]

    code, out = run_cli(["migrate", "--migrations", str(mdir)], capsys)
    assert code == 0 and out.splitlines() == ["applied  0002 b", "1 migration(s) applied"]

    code, out = run_cli(["status", "--migrations", str(mdir)], capsys)
    assert code == 0 and "2 applied, 0 pending, 0 modified" in out


def test_status_and_migrate_with_modified(fake, mdir, capsys):
    run_cli(["migrate", "--migrations", str(mdir)], capsys)
    (mdir / "0002_b.cypher").write_text("MATCH (n:A) SET n.y = 2;", encoding="utf-8")
    fake.records[7] = {"version": 7, "name": "gone", "checksum": "x"}
    code, out = run_cli(["status", "--migrations", str(mdir)], capsys)
    assert code == 1 and "modified  0002 b" in out and "unknown   0007" in out
    code, out = run_cli(["migrate", "--migrations", str(mdir)], capsys)
    assert code == 1 and out.startswith("error: applied migrations changed since they ran: 0002 b")
    code, out = run_cli(["migrate", "--migrations", str(mdir), "--allow-modified"], capsys)
    assert code == 0 and "0 migration(s) applied" in out


def test_python_dash_m_entry_point(monkeypatch):
    monkeypatch.setattr(cli, "main", lambda: 0)
    with pytest.raises(SystemExit) as info:
        runpy.run_module("naip.kg_schema", run_name="__main__")
    assert info.value.code == 0


def test_real_client_helpers_use_naip_neo4j(monkeypatch):
    import naip.neo4j as neo4j_pkg

    sentinel = object()
    closed: list[bool] = []
    monkeypatch.setattr(neo4j_pkg, "get_client", lambda: sentinel)
    monkeypatch.setattr(neo4j_pkg, "close_all", lambda: closed.append(True))
    assert cli.get_client() is sentinel
    cli.close_client()
    assert closed == [True]
