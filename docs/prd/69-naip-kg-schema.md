Issue: bnairn/naip-platform#69

# naip-kg-schema 0.1.0: Neo4j schema as code, with versioned migrations

Status: proposed. Bryan merging this file approves it; the planner then splits it into build issues.

## Need

Three apps own a Neo4j schema. Each one sets it up its own way, and none of them records what has been applied.

| App (by shape) | What it does today | Where the gaps are |
|---|---|---|
| **A: a work-graph service on Aura** (an MCP server plus nightly batch jobs) | 14 numbered `schema/NNN_*.cypher` files (constraints, lookup indexes, six 1536-d vector indexes). A 30-line `init-schema` CLI command reads them in name order, drops whole-line `//` comments, splits on `;` and runs each statement. Two tests cover the parser. It is run by hand. | No record of which files have run, so every run repeats all 14. One file also backfills data (a `MATCH ... MERGE` over about 700 relationships), so that backfill re-runs on every `init-schema`. It is idempotent, but it costs a full scan each time. The vector index dimension is hardcoded at 1536 while the embedding dimension is a setting, and `IF NOT EXISTS` silently keeps an old index if the two ever differ. Its healthcheck lists constraints and indexes but doesn't compare them with the files. |
| **B: a digital-twin app with batch ingesters** (Aura, plus a read-only MCP server) | A 48-line `schema` module with the same runner: name-ordered `.cypher` files, comments stripped, split on `;`. One directory holds both constraints and seed data. Three ingesters also run their own `CREATE CONSTRAINT IF NOT EXISTS` before writing, and three of those constraints are in no `.cypher` file. | The schema lives in four places. Its comment stripper cuts at any `//`, which its own comment says would break a string literal containing `//` (a URL). No record of what ran. A proposed decision in that app adds a vector index and a full-text index over document chunks, with a different embedding model and dimension from app A. |
| **C: a chat assistant (FastAPI + Neo4j memory)** | A 78-line `initialize_schema()` method with 52 inline `CREATE CONSTRAINT`/`CREATE INDEX` statements and two 1536-d vector indexes, run at every API startup. A failed vector index is logged as a warning. One test greps the source for two constraint names. A one-off script did an earlier data backfill by hand. | Its last constraint change had to wait for approval with a manual duplicate check, because `CREATE CONSTRAINT` fails on existing duplicates and that would have stopped the API at startup. Nothing checks for duplicates before creating a uniqueness constraint. Vector dimensions are hardcoded here too. |

The other two apps don't need it. A chief-of-staff agent reads app A's graph but owns no schema, and a small
web service stores its data in SQLite.

Duplicated code: two copies of the same `.cypher` file runner (A and B, about 80 lines between them, each with
its own comment-stripping trade-off) and a third, inline form (C). All three would use the package in their next
migration: A and B to replace their runners, C to replace its startup method. That meets the bar of two or more
apps.

What weakens the case: all three runners work today, and none has caused a production failure that I found. The
value is in what none of them does: record what has run (so data backfills run once), check for duplicates
before adding a uniqueness constraint, flag a vector index whose dimension no longer matches the embedding
model, and parse `.cypher` files correctly. App B's planned vector index and app C's chosen embedding model
make the dimension check more than theoretical.

## Problem

- Each app writes its own way to get constraints and indexes into its database, and two of them parse `.cypher`
  files with a naive split on `;`.
- Nothing records what has run. A migration that changes data either runs again on every apply or becomes a
  hand-run script.
- `CREATE ... IF NOT EXISTS` matches on the name, not the definition, so an index whose definition changed
  (a vector index's dimension, a different property) keeps its old form with no error. No app compares the live
  schema with what it declares.
- A new uniqueness constraint fails if the data already has duplicates. In an app that applies its schema at
  startup, that failure stops the service.

## Goals

1. **Declared schema objects:** `UniqueConstraint`, `KeyConstraint`, `ExistsConstraint`, `RangeIndex`,
   `TextIndex`, `FulltextIndex` and `VectorIndex` as frozen dataclasses, grouped in a `Schema`. Each renders
   to one `CREATE ... IF NOT EXISTS` statement with an explicit name. Relationship-type variants via `rel=True`.
   A vector index takes its dimension as an argument, so an app passes its embedding setting rather than a literal.
2. **`plan(client, schema) -> SchemaPlan`:** read `SHOW CONSTRAINTS` and `SHOW INDEXES` and sort every declared
   object into `missing`, `present`, or `changed` (same name, different labels, properties, type, vector
   dimension or similarity function). List live objects the schema doesn't declare as `undeclared`, and indexes
   whose state is `FAILED` or `POPULATING`. Read-only.
3. **`apply(client, schema) -> SchemaPlan`:** create the `missing` objects only. Before creating a uniqueness,
   key or existence constraint, run a preflight count of rows that would violate it. If any do, raise
   `SchemaConflict` naming the constraint, label, properties and violation count, and create nothing from that
   call. Never drop or alter anything: a `changed` object raises `SchemaDrift` unless `allow_drift=True` (then it
   is reported and left alone). Optionally wait for new indexes to come online (`wait=True`, `db.awaitIndexes`
   with a timeout).
4. **Versioned migrations:** a directory of `NNNN_name.cypher` files (or Python callables taking a session),
   each applied once, in version order. Each applied migration is recorded as a
   `(:NaipSchemaMigration {version, name, checksum, applied_at, duration_ms})` node in the app's own database,
   with a uniqueness constraint on `version` that the package creates itself.
   - `status()` lists `applied`, `pending` and `modified` (applied, but its file's checksum has changed since).
   - `migrate()` runs pending migrations. Each statement runs in its own auto-commit transaction, because Neo4j
     can't mix schema and data writes in one transaction and `CALL { } IN TRANSACTIONS` needs auto-commit.
     The record is written only after every statement in the migration succeeds; a failure leaves it pending
     and stops the run. So a migration must be idempotent (`IF NOT EXISTS`, `MERGE`), and the docs say so.
   - A `modified` migration stops `migrate()` unless `allow_modified=True`.
   - `baseline(up_to=version)` records migrations as applied without running them, for databases that ran the
     app's old runner (app A's 14 files).
5. **A correct `.cypher` splitter:** `split_statements(text)` splits on `;` outside `//` and `/* */` comments
   and outside single-, double- and backtick-quoted strings (with escapes). Both copies it replaces get this
   wrong in different ways.
6. **A small CLI** for deploy steps and manual runs: `python -m naip.kg_schema plan|apply|status|migrate|baseline
   --schema <module:attr> --migrations <dir>`, reading `NEO4J_*` through naip-neo4j. `plan` and `status` exit
   non-zero when there is drift, a pending migration or a modified one, so a CI job or healthcheck can use them.
7. **Content-free by default:** logs and errors name objects, labels, properties, versions and counts, never
   property values (preflight counts violations; it never returns the duplicated values) and never migration
   parameters.

## Non-goals

- **No automatic drops, renames or rebuilds.** A changed vector index is reported, not recreated: dropping one
  takes search offline until it repopulates, and the re-embedding cost is the app's decision. A drop goes in an
  explicit migration.
- **No down-migrations or rollback.** Neo4j schema changes aren't transactional with data, and none of the three
  apps has ever reversed one. A fix is a new forward migration.
- **No ORM, models or query building.** The package manages constraints, indexes and the migration record.
- **No seed data management.** App B's seed files stay outside the migration directory, run the way they are now.
- **No locking across processes in 0.1.0.** Each app runs its schema from one process (a CLI, a deploy step, or a
  single API container). If two `migrate()` runs race, the second fails on the record's uniqueness constraint
  after running an idempotent migration. A lock node can come later if an app scales out.
- **No async API.** All three callers are sync (a CLI and a startup hook).
- **No embedding or vector search.** naip-embeddings (#68) produces vectors; this package only declares the index
  they go in. Retrieval belongs to rag-kit.
- **No schema for naip's own data.** NP-0018 still holds: no Neo4j trace sink and no shared store.

## Public API sketch

```python
# naip.kg_schema
@dataclass(frozen=True)
class UniqueConstraint:
    name: str
    label: str
    properties: tuple[str, ...]        # one or more (composite)
    rel: bool = False                  # True: relationship type instead of node label

@dataclass(frozen=True)
class KeyConstraint: ...               # same fields; Enterprise/Aura only
@dataclass(frozen=True)
class ExistsConstraint: ...            # one property

@dataclass(frozen=True)
class RangeIndex:
    name: str
    label: str
    properties: tuple[str, ...]
    rel: bool = False

@dataclass(frozen=True)
class TextIndex: ...                   # one property
@dataclass(frozen=True)
class FulltextIndex:
    name: str
    labels: tuple[str, ...]
    properties: tuple[str, ...]
    rel: bool = False

@dataclass(frozen=True)
class VectorIndex:
    name: str
    label: str
    property: str
    dimensions: int
    similarity: Literal["cosine", "euclidean"] = "cosine"
    rel: bool = False

SchemaObject = UniqueConstraint | KeyConstraint | ExistsConstraint | RangeIndex | TextIndex | FulltextIndex | VectorIndex

class Schema:
    def __init__(self, objects: Iterable[SchemaObject]) -> None: ...   # raises on duplicate names
    def statements(self) -> list[str]: ...                             # CREATE ... IF NOT EXISTS, in order

@dataclass(frozen=True)
class Change:
    name: str
    field: str                 # "dimensions", "properties", "labels", "type", ...
    declared: object
    live: object

@dataclass(frozen=True)
class SchemaPlan:
    missing: list[SchemaObject]
    present: list[SchemaObject]
    changed: list[Change]
    undeclared: list[str]          # live names the schema doesn't declare (the migration record's own excluded)
    not_online: dict[str, str]     # name -> "POPULATING" | "FAILED"
    @property
    def clean(self) -> bool: ...   # nothing missing, changed or not online

def plan(client: Neo4j, schema: Schema) -> SchemaPlan: ...
def apply(client: Neo4j, schema: Schema, *, allow_drift: bool = False,
          wait: bool = False, timeout_s: int = 300) -> SchemaPlan: ...

class SchemaConflict(Exception): ...   # .constraint, .label, .properties, .violations (an int)
class SchemaDrift(Exception): ...      # .changes: list[Change]

# naip.kg_schema.migrations
@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    checksum: str              # sha256 of the file text, or of the callable's source
    run: Callable[[Session], None]

def load_dir(path: Path) -> list[Migration]: ...   # NNNN_name.cypher; raises on two files with one version
def status(client: Neo4j, migrations: list[Migration]) -> MigrationStatus: ...   # applied / pending / modified
def migrate(client: Neo4j, migrations: list[Migration], *, allow_modified: bool = False,
            dry_run: bool = False) -> list[Migration]: ...                     # returns those it ran
def baseline(client: Neo4j, migrations: list[Migration], *, up_to: int) -> list[Migration]: ...

def split_statements(text: str) -> list[str]: ...
```

Usage (an API that applies declared objects at startup, and a CLI that runs migrations):

```python
from naip.kg_schema import Schema, UniqueConstraint, RangeIndex, VectorIndex, apply

SCHEMA = Schema([
    UniqueConstraint("note_id_unique", "Note", ("id",)),
    RangeIndex("note_user_id", "Note", ("user_id",)),
    VectorIndex("note_embedding", "Note", "embedding", dimensions=settings.embedding_dimensions),
])

apply(get_client(), SCHEMA)        # creates what's missing; raises SchemaConflict before a constraint that would fail
```

```bash
python -m naip.kg_schema status  --migrations schema/      # exit 1 if anything is pending or modified
python -m naip.kg_schema baseline --migrations schema/ --up-to 14   # once, on a database the old runner set up
python -m naip.kg_schema migrate --migrations schema/
python -m naip.kg_schema plan    --schema app.schema:SCHEMA        # exit 1 on drift or a FAILED index
```

## Dependencies

- **naip-neo4j** (`>=0.1.1`): the client, its sessions and `run_retryable`. Migrations use `client.session()` and
  auto-commit `run`, not `write()`, because `write()` uses managed transactions.
- **naip-config** (through naip-neo4j): the CLI reads `NEO4J_*` the same way every app does. No new environment
  variable.
- **No third-party dependency** beyond the `neo4j` driver naip-neo4j already brings. The CLI uses `argparse`.
- Logs go through the standard `logging` module. naip-obs isn't required; no new event type, so the event
  schema in ARCHITECTURE.md is unchanged.

## Acceptance criteria

All tests offline, against a fake session that records statements and returns canned `SHOW CONSTRAINTS` /
`SHOW INDEXES` rows. One integration test, skipped unless `NEO4J_URI` is set.

- [ ] `naip-kg-schema` 0.1.0 in the workspace with README, CHANGELOG and tests; `scripts/verify.py` passes;
      coverage stays at or above the CI gate.
- [ ] Each object type renders the exact `CREATE ... IF NOT EXISTS` statement for nodes and, where Neo4j allows
      it, relationships (snapshot tests). `Schema` raises on two objects with the same name.
- [ ] `plan()` sorts declared objects into `missing`, `present` and `changed`. A live 1536-d vector index declared
      at 1024 is `changed` with `field="dimensions"`; a different similarity function or property list is
      `changed` too. Live objects not declared are `undeclared`; the migration record's own constraint is not.
      A `FAILED` index is in `not_online` and makes `clean` false.
- [ ] `apply()` sends `CREATE` only for `missing` objects, and sends no `DROP` in any test.
- [ ] Preflight: with the fake returning 3 violations for a new uniqueness constraint, `apply()` raises
      `SchemaConflict` with `violations == 3` before sending any `CREATE`, and the exception text contains no
      property value (a sentinel value in the fake data never appears in the message or captured logs).
      Composite and relationship constraints get the right preflight query.
- [ ] `apply()` raises `SchemaDrift` on a `changed` object, and with `allow_drift=True` creates the missing
      objects and leaves the changed one alone.
- [ ] `wait=True` calls `db.awaitIndexes` with the timeout after creating indexes, and not when nothing was created.
- [ ] `split_statements` keeps `;` and `//` inside single-, double- and backtick-quoted strings (including escaped
      quotes), drops `//` and `/* */` comments including ones containing `;`, and parses every `.cypher` file
      shape the two current runners handle (a fixture copied from their test cases, by shape, with no app
      labels).
- [ ] `load_dir` orders by version, rejects two files with the same version and ignores files that don't match
      `NNNN_name.cypher`.
- [ ] `migrate()` runs only pending migrations, in order, each statement in its own auto-commit `run`, and writes
      one record per migration after its last statement succeeds. A failing statement leaves that migration
      unrecorded, raises, and runs nothing after it.
- [ ] A second `migrate()` runs nothing. Editing an applied file makes `status()` report it `modified`, and
      `migrate()` refuses to run until `allow_modified=True`.
- [ ] `baseline(up_to=14)` records 1–14 without running a statement; `dry_run=True` runs and records nothing.
- [ ] Python-callable migrations get the same ordering, recording and checksum handling as files.
- [ ] CLI: `status` and `plan` exit 0 when clean and 1 when pending, modified or drifted; `migrate` and `apply`
      print what they did by name only.
- [ ] Integration test (skipped without `NEO4J_URI`): apply a small schema, `plan` is clean, change a vector
      dimension and see `changed`, run two migrations then a third, baseline a fresh database.
- [ ] No imports of FastAPI, LangChain or any agent framework.
- [ ] README.md lists naip-kg-schema in its package table and both install blocks; ARCHITECTURE.md gets a
      naip-kg-schema section and a dependency-table row.

## Rollout

1. **naip-kg-schema 0.1.0:** the package and its docs. A new package arrives with a version, so merging it is the
   release: the PR sets `version = "0.1.0"`, is labelled `needs-approval`, and Bryan merges it (as with
   naip-config, #32, and naip-neo4j, #33). The template doesn't get it (open question 5).
2. **App A (work-graph service):** `init-schema` becomes a call to `migrate()` over its existing `schema/`
   directory (renamed to four-digit versions, or `load_dir` accepts three; the build issue decides). Its
   production database was set up by the old runner, so the first run is `baseline --up-to 14`, then
   `migrate` for anything newer. The healthcheck adds `status()` and a `plan()` over its six vector indexes
   declared with `EMBEDDING_DIMENSIONS`, so a dimension mismatch is reported. Deletes the 30-line runner and its
   parser tests. Goes first: its schema is applied by hand from a CLI, not at startup, so a mistake can't stop a
   service. **Needs Bryan:** the baseline writes migration-record nodes to the live database (AUTONOMY.md:
   schema migrations on live data), and he runs it.
3. **App B (digital twin):** split `cypher/` into a migration directory (schema) and a seed directory (left as it
   is), move the three constraints its ingesters create inline into a migration, and replace its schema module
   with the package. Baseline on production, then migrate. Its planned vector and full-text indexes then arrive
   as a migration or declared objects, with the dimension from its embedding setting. Deletes the 48-line runner
   and the inline `CREATE CONSTRAINT` calls. **Needs Bryan** for the production baseline, as in step 2.
4. **App C (chat assistant):** `initialize_schema()` becomes a declared `Schema` passed to `apply()` at startup,
   with vector dimensions from its embedding setting. A future uniqueness constraint then fails with a clear
   `SchemaConflict` naming the constraint and count, instead of a raw driver error. Startup keeps its current
   behaviour for a vector index that can't be created (logged, not fatal) via a `try`/`except` around that
   object or `allow_drift`, as the build issue decides. Deletes about 75 lines. Goes last: merging deploys to
   production and runs against the live database at startup. **Needs Bryan's approval** (startup path on live
   data). No migrations directory until it has a data migration to run.

Each app step is one PR in that app's repo, filed there with app-specific detail, and waits for the release in
step 1 and the pin-bump PR it triggers.

## Open questions for Bryan

1. **Record applied migrations in each app's own graph?** The alternative is no record, with every migration
   re-run idempotently, as today. **Recommended: record them** as `NaipSchemaMigration` nodes. It's the only way
   a data backfill runs once, and `status()` needs it. The cost is one small label in each graph, which app A's
   and app B's text-to-Cypher tools would see; their schema descriptions should leave it out.
2. **What may run at startup?** **Recommended: declared objects only** (`apply()`, which is additive and
   preflighted). Versioned migrations run from the CLI or an explicit deploy step, never on API startup, so a slow
   or failing backfill can't hold up a deploy or a restart.
3. **Both layers in 0.1.0, or migrations only?** Migrations alone would cover apps A and B, but not drift
   detection or the preflight that app C needs. **Recommended: both.** The declared layer is the smaller of the two
   (dataclasses, rendering and a `SHOW` comparison).
4. **Should `apply()` ever drop and recreate a changed index?** **Recommended: never automatically.** Report
   `changed` and leave the rebuild to an explicit migration. A vector index rebuild takes search offline until it
   repopulates, and a dimension change usually means re-embedding, which costs money.
5. **Template:** should the copier template get naip-kg-schema? **Recommended: no.** Generated apps don't
   include Neo4j code beyond the settings class today. Add it when the template gets a Neo4j option.
