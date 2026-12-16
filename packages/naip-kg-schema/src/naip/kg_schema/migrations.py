"""Versioned migrations, each applied once and recorded as a ``NaipSchemaMigration`` node in the app's graph.

    migrations = load_dir(Path("schema"))           # 0001_constraints.cypher, 0002_backfill.cypher, ...
    status(client, migrations).pending
    migrate(client, migrations)                     # runs the pending ones, in version order

Each statement runs in its own auto-commit transaction (``session.run``), because Neo4j can't mix schema and
data writes in one transaction and ``CALL { } IN TRANSACTIONS`` needs auto-commit. A migration is recorded only
after all its statements succeed, so a failure leaves it pending and it runs again from the start next time:
**write migrations to be idempotent** (``IF NOT EXISTS``, ``MERGE``). There are no down-migrations; a fix is a
new forward migration. Run migrations from a CLI or a deploy step, not at API startup.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
import logging
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from naip.kg_schema._cypher import split_statements
from naip.kg_schema.plan import RECORD_CONSTRAINT, RECORD_LABEL

if TYPE_CHECKING:
    from neo4j import Session

    from naip.neo4j import Neo4j

log = logging.getLogger("naip.kg_schema")

FILE_RE = re.compile(r"^(\d+)_(\w+)\.cypher$")

RECORD_CONSTRAINT_STATEMENT = (f"CREATE CONSTRAINT {RECORD_CONSTRAINT} IF NOT EXISTS "
                               f"FOR (m:{RECORD_LABEL}) REQUIRE m.version IS UNIQUE")
READ_RECORDS = (f"MATCH (m:{RECORD_LABEL}) "
                "RETURN m.version AS version, m.name AS name, m.checksum AS checksum ORDER BY version")
WRITE_RECORD = (f"CREATE (m:{RECORD_LABEL} {{version: $version, name: $name, checksum: $checksum, "
                "applied_at: datetime(), duration_ms: $duration_ms, baseline: $baseline})")
UPDATE_CHECKSUM = (f"MATCH (m:{RECORD_LABEL} {{version: $version}}) "
                   "SET m.checksum = $checksum, m.checksum_accepted_at = datetime()")


def checksum(text: str) -> str:
    """sha256 of ``text`` with line endings normalised, so a CRLF checkout doesn't look modified."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Migration:
    """One forward migration. ``run(session)`` does the work; ``checksum`` detects edits after it was applied."""

    version: int
    name: str
    checksum: str
    run: Callable[[Session], None] = field(repr=False, compare=False)

    @classmethod
    def from_cypher(cls, version: int, name: str, text: str) -> Migration:
        """A migration that runs each statement of ``text`` in its own auto-commit ``session.run``."""
        statements = split_statements(text)

        def run(session: Session) -> None:
            for i, statement in enumerate(statements, 1):
                try:
                    session.run(statement).consume()
                except Exception as exc:
                    log.error("naip.kg_schema: migration %04d %s failed at statement %d of %d (%s)",
                              version, name, i, len(statements), type(exc).__name__)
                    raise

        return cls(version, name, checksum(text), run)

    @classmethod
    def from_callable(cls, version: int, name: str, fn: Callable[[Session], None]) -> Migration:
        """A Python migration. Its checksum is the sha256 of ``fn``'s source, so editing it shows as modified."""
        try:
            source = inspect.getsource(fn)
        except (OSError, TypeError):
            source = f"{getattr(fn, '__module__', '')}.{getattr(fn, '__qualname__', repr(fn))}"
        return cls(version, name, checksum(source), fn)

    @property
    def label(self) -> str:
        return f"{self.version:04d} {self.name}"


def load_dir(path: Path | str) -> list[Migration]:
    """``<digits>_<name>.cypher`` files in ``path``, ordered by the integer version.

    ``1_``, ``01_`` and ``0001_`` all mean version 1; two files with the same version raise ``ValueError``.
    Files that don't match the pattern (seed data, READMEs) are ignored.
    """
    found: dict[int, Path] = {}
    migrations: list[Migration] = []
    for file in sorted(Path(path).iterdir()):
        match = FILE_RE.match(file.name)
        if not match or not file.is_file():
            continue
        version = int(match.group(1))
        if version in found:
            raise ValueError(f"migrations: {found[version].name} and {file.name} both have version {version}")
        found[version] = file
        migrations.append(Migration.from_cypher(version, match.group(2), file.read_text(encoding="utf-8")))
    return sorted(migrations, key=lambda m: m.version)


def _ordered(migrations: Iterable[Migration]) -> list[Migration]:
    ordered = sorted(migrations, key=lambda m: m.version)
    for a, b in itertools.pairwise(ordered):
        if a.version == b.version:
            raise ValueError(f"migrations: {a.name} and {b.name} both have version {a.version}")
    return ordered


@dataclass(frozen=True)
class MigrationStatus:
    applied: list[Migration]
    pending: list[Migration]
    modified: list[Migration]          # applied, but the checksum has changed since
    unknown: list[int]                 # recorded versions with no migration in the list

    @property
    def clean(self) -> bool:
        """Nothing pending or modified."""
        return not (self.pending or self.modified)


class MigrationModified(Exception):
    """An applied migration has been edited since. ``migrate(allow_modified=True)`` accepts the new checksum."""

    def __init__(self, modified: list[Migration]) -> None:
        self.modified = modified
        super().__init__("applied migrations changed since they ran: " + ", ".join(m.label for m in modified)
                         + ". Revert the edit and add a new migration, or pass allow_modified=True.")


def _records(client: Neo4j) -> dict[int, dict[str, Any]]:
    with client.session() as session:
        return {int(r["version"]): dict(r) for r in session.run(READ_RECORDS).data()}


def status(client: Neo4j, migrations: Iterable[Migration]) -> MigrationStatus:
    """Which migrations are applied, pending or modified. Read-only."""
    ordered = _ordered(migrations)
    records = _records(client)
    applied, pending, modified = [], [], []
    for m in ordered:
        record = records.get(m.version)
        if record is None:
            pending.append(m)
        elif record.get("checksum") != m.checksum:
            modified.append(m)
        else:
            applied.append(m)
    unknown = sorted(set(records) - {m.version for m in ordered})
    return MigrationStatus(applied, pending, modified, unknown)


def _record(session: Any, m: Migration, duration_ms: int, *, baseline: bool) -> None:
    session.run(WRITE_RECORD, {"version": m.version, "name": m.name, "checksum": m.checksum,
                               "duration_ms": duration_ms, "baseline": baseline}).consume()


def migrate(client: Neo4j, migrations: Iterable[Migration], *, allow_modified: bool = False,
            dry_run: bool = False) -> list[Migration]:
    """Run the pending migrations in version order; return those it ran (or would run, with ``dry_run``).

    A modified migration raises ``MigrationModified`` before anything runs, unless ``allow_modified=True``:
    then its record takes the new checksum and it is not run again. A failing statement raises the driver's
    error, leaves that migration unrecorded and runs nothing after it.
    """
    current = status(client, migrations)
    if current.modified and not allow_modified:
        raise MigrationModified(current.modified)
    if dry_run:
        return list(current.pending)
    ran: list[Migration] = []
    with client.session() as session:
        session.run(RECORD_CONSTRAINT_STATEMENT).consume()
        for m in current.modified:
            session.run(UPDATE_CHECKSUM, {"version": m.version, "checksum": m.checksum}).consume()
            log.warning("naip.kg_schema: accepted the edited migration %s (not run again)", m.label)
        for m in current.pending:
            started = time.monotonic()
            try:
                m.run(session)
            except Exception as exc:
                log.error("naip.kg_schema: migration %s failed (%s); not recorded, and nothing after it ran",
                          m.label, type(exc).__name__)
                raise
            duration_ms = int((time.monotonic() - started) * 1000)
            _record(session, m, duration_ms, baseline=False)
            log.info("naip.kg_schema: applied migration %s in %d ms", m.label, duration_ms)
            ran.append(m)
    return ran


def baseline(client: Neo4j, migrations: Iterable[Migration], *, up_to: int) -> list[Migration]:
    """Record every unrecorded migration up to version ``up_to`` as applied, without running it.

    For a database an older runner already set up. Returns the migrations it recorded.
    """
    current = status(client, migrations)
    todo = [m for m in current.pending if m.version <= up_to]
    with client.session() as session:
        session.run(RECORD_CONSTRAINT_STATEMENT).consume()
        for m in todo:
            _record(session, m, 0, baseline=True)
            log.info("naip.kg_schema: recorded migration %s as applied (baseline, not run)", m.label)
    return todo
