# naip-kg-schema

Neo4j schema as code for Nairn AI Projects: declared constraints and indexes that are checked against the live
database, a duplicate preflight before every new constraint, and versioned migrations recorded in the app's own
graph. Design: [`docs/prd/69-naip-kg-schema.md`](../../docs/prd/69-naip-kg-schema.md).

```
naip-kg-schema>=0.1.0,<0.2
```

It depends on naip-neo4j (which brings naip-config and the `neo4j` driver) and nothing else.

## Declared objects

```python
from naip.kg_schema import Schema, UniqueConstraint, RangeIndex, VectorIndex, apply, plan
from naip.neo4j import get_client

SCHEMA = Schema([
    UniqueConstraint("note_id_unique", "Note", ("id",)),
    RangeIndex("note_user_id", "Note", ("user_id",)),
    VectorIndex("note_embedding", "Note", "embedding", dimensions=settings.embedding_dimensions),
])

plan(get_client(), SCHEMA)     # read-only: missing, present, changed, undeclared, not_online
apply(get_client(), SCHEMA)    # creates what's missing; safe at startup
```

| Class | Renders |
|---|---|
| `UniqueConstraint(name, label, properties, rel=False)` | `CREATE CONSTRAINT name IF NOT EXISTS FOR (n:Label) REQUIRE n.p IS UNIQUE` (composite: `(n.a, n.b)`) |
| `KeyConstraint(name, label, properties, rel=False)` | `... REQUIRE n.p IS NODE KEY` (`IS RELATIONSHIP KEY` with `rel=True`) |
| `ExistsConstraint(name, label, property, rel=False)` | `... REQUIRE n.p IS NOT NULL` |
| `RangeIndex(name, label, properties, rel=False)` | `CREATE INDEX name IF NOT EXISTS FOR (n:Label) ON (n.a, n.b)` |
| `TextIndex(name, label, property, rel=False)` | `CREATE TEXT INDEX ... ON (n.p)` |
| `FulltextIndex(name, labels, properties, rel=False)` | `CREATE FULLTEXT INDEX ... FOR (n:A\|B) ON EACH [n.p, n.q]` |
| `VectorIndex(name, label, property, dimensions, similarity="cosine", rel=False)` | `CREATE VECTOR INDEX ... OPTIONS {indexConfig: {...}}` |

`rel=True` declares the object on a relationship type (`FOR ()-[r:TYPE]-()`). **`KeyConstraint` and
`ExistsConstraint` need Neo4j Enterprise or Aura**; Community Edition refuses them. Names, labels and properties
that aren't plain identifiers are backtick-quoted. `Schema` raises on two objects with the same name;
`Schema.statements()` lists the `CREATE` statements in order.

Don't declare a `RangeIndex` on the same label and properties as a uniqueness or key constraint: the constraint
already brings that index. `plan()` doesn't match constraint-backing indexes, so the extra index shows as
`missing`, and `apply()` then fails on Neo4j's "equivalent index already exists" error.

### `plan(client, schema) -> SchemaPlan`

Reads `SHOW CONSTRAINTS YIELD *` and `SHOW INDEXES YIELD *` (only the standard columns, so it works on
Neo4j-compatible servers too) and sorts each declared object:

- `present`: a live object with that name and the same definition.
- `changed`: a list of `Change(name, field, declared, live)`. `field` is `type`, `entity` (node or relationship),
  `labels`, `properties`, `dimensions` or `similarity`. `IF NOT EXISTS` matches on the name, so without this a
  vector index declared at 1024 dimensions would silently stay at 1536. When no live object has the declared name
  but one has the same definition under another name, that is `field="name"` (`CREATE ... IF NOT EXISTS` would do
  nothing for it either).
- `missing`: neither.

`undeclared` lists live constraints and indexes the schema doesn't declare, leaving out the indexes Neo4j creates
to back a constraint, the default `LOOKUP` indexes and the migration record's own constraint. `not_online` maps
every index that is `POPULATING` or `FAILED` to its state. `clean` is true when nothing is missing, changed or
not online.

### `apply(client, schema, *, allow_drift=False, wait=False, timeout_s=300) -> SchemaPlan`

Creates the `missing` objects only, and returns the plan it acted on (`missing` is what it created).

- **Never drops, alters or rebuilds.** A `changed` object raises `SchemaDrift` (`.changes`) before anything is
  created. With `allow_drift=True` it is logged and left alone, and the rest is created. A drop or rebuild goes in
  an explicit migration: a rebuilt vector index takes search offline until it repopulates.
- **Preflight.** Before creating anything, each missing uniqueness, key or existence constraint gets a count of
  the nodes (or relationships) that would violate it: values held by more than one entity, or a missing
  property. If any count is above zero, `SchemaConflict` (`.constraint`, `.label`, `.properties`,
  `.violations`) is raised and nothing is created. The queries return counts only, so no property value reaches
  the exception or the logs.
- `wait=True` calls `db.awaitIndexes(timeout_s)` after creating an index (a constraint's backing index is built
  when the constraint is created).

## Versioned migrations

```python
from pathlib import Path
from naip.kg_schema.migrations import Migration, baseline, load_dir, migrate, status

migrations = load_dir(Path("schema"))            # 0001_constraints.cypher, 0002_backfill.cypher, ...
migrations.append(Migration.from_callable(3, "split_names", split_names))   # fn(session) -> None
status(client, migrations)                       # .applied, .pending, .modified, .unknown, .clean
migrate(client, migrations)                      # runs the pending ones, returns them
baseline(client, migrations, up_to=14)           # once, on a database an older runner set up
```

- File names are `<digits>_<name>.cypher`; the version is the integer, so `1_`, `01_` and `0001_` all mean 1. Two
  files with the same version raise `ValueError`. Other files (seed data, READMEs) are ignored.
- Each applied migration is a `(:NaipSchemaMigration {version, name, checksum, applied_at, duration_ms, baseline})`
  node in the app's database, with a uniqueness constraint on `version` (`naip_schema_migration_version`) that
  `migrate()` and `baseline()` create. Leave the label out of any schema description a text-to-Cypher tool sees.
- Each statement runs in its own auto-commit transaction (`session.run`), because Neo4j can't mix schema and data
  writes in one transaction and `CALL { } IN TRANSACTIONS` needs auto-commit. The record is written after the
  migration's last statement succeeds. A failing statement raises the driver's error, leaves that migration
  pending and runs nothing after it, so the next `migrate()` runs it again from the start. **Write migrations to
  be idempotent** (`IF NOT EXISTS`, `MERGE`).
- `checksum` is the sha256 of the file text (line endings normalised) or of a callable's source. An applied
  migration whose checksum has changed is `modified`, and `migrate()` raises `MigrationModified` before running
  anything. `allow_modified=True` stores the new checksum, without running it again, and goes on.
- `migrate(dry_run=True)` returns what would run and runs and records nothing.
- No down-migrations: a fix is a new forward migration. No lock across processes: if two `migrate()` runs race,
  the second fails on the record's uniqueness constraint.
- Run migrations from the CLI or a deploy step, not at API startup. Only `apply()` is meant for startup.

`split_statements(text)` is the parser `load_dir` uses: it splits on `;` outside `//` and `/* */` comments and
outside single-, double- and backtick-quoted strings (backslash escapes in quotes, doubled backticks).

## CLI

```bash
python -m naip.kg_schema status   --migrations schema/              # exit 1 if anything is pending or modified
python -m naip.kg_schema baseline --migrations schema/ --up-to 14
python -m naip.kg_schema migrate  --migrations schema/ [--dry-run] [--allow-modified]
python -m naip.kg_schema plan     --schema app.schema:SCHEMA        # exit 1 on drift, a missing object or a FAILED index
python -m naip.kg_schema apply    --schema app.schema:SCHEMA [--allow-drift] [--wait --timeout 300]
```

The client is naip-neo4j's `get_client()` (`NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE`).
Output names objects and migrations, never data. A driver error (`neo4j.exceptions.Neo4jError`) exits 1 and prints
only its type and code to stderr, because Neo4j's message can quote a property value (a duplicate key, say).

## Logging

Through the standard `logging` module, logger `naip.kg_schema`. Messages name objects, labels, properties,
versions and counts. They never carry property values, migration parameters or a driver error's message (only its
type). There is no naip-obs event.
