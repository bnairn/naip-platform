# naip-kg-schema changelog

## 0.1.0 (2026-12-16)
- New package (#81, PRD #69): Neo4j schema as code. Depends on `naip-neo4j>=0.1.1` only.
- Declared objects as frozen dataclasses: `UniqueConstraint`, `KeyConstraint`, `ExistsConstraint`, `RangeIndex`,
  `TextIndex`, `FulltextIndex`, `VectorIndex` (relationship variants with `rel=True`), grouped in a `Schema` that
  rejects duplicate names. Each renders one named `CREATE ... IF NOT EXISTS` statement.
- `plan(client, schema)` reads `SHOW CONSTRAINTS YIELD *` / `SHOW INDEXES YIELD *` and returns a `SchemaPlan`:
  `missing`, `present`, `changed` (`Change` for type, entity, labels, properties, vector dimensions or similarity,
  and `field="name"` for the same definition under another name), `undeclared` (without constraint-backing
  indexes, `LOOKUP` indexes or the migration record's constraint), `not_online` and `clean`.
- `apply(client, schema, allow_drift=False, wait=False, timeout_s=300)` creates missing objects only. It never
  drops or alters anything; a changed object raises `SchemaDrift` unless `allow_drift=True`. A count-only
  preflight raises `SchemaConflict` before anything is created if existing data would break a new uniqueness,
  key or existence constraint. `wait=True` calls `db.awaitIndexes`.
- `naip.kg_schema.migrations`: `Migration` (`from_cypher`, `from_callable`), `load_dir` (`<digits>_<name>.cypher`,
  integer versions, duplicates raise), `status`, `migrate` (each statement auto-commit, recorded as a
  `NaipSchemaMigration` node after the last one succeeds; `allow_modified`, `dry_run`), `baseline(up_to=...)`.
- `split_statements(text)`: splits on `;` outside comments and quoted strings.
- CLI: `python -m naip.kg_schema plan|apply|status|migrate|baseline`; `plan` and `status` exit 1 when not clean.
  A driver error exits 1 and prints only its type and Neo4j code, never its message.
- Logs through `logging` (`naip.kg_schema`) with names and counts only; no naip-obs event.
