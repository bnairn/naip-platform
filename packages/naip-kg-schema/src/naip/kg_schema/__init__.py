"""naip-kg-schema: Neo4j schema as code, with versioned migrations.

    from naip.kg_schema import Schema, UniqueConstraint, VectorIndex, apply, plan

    SCHEMA = Schema([
        UniqueConstraint("note_id_unique", "Note", ("id",)),
        VectorIndex("note_embedding", "Note", "embedding", dimensions=settings.embedding_dimensions),
    ])
    apply(get_client(), SCHEMA)     # creates what's missing; never drops; preflights new constraints

Versioned migrations are in ``naip.kg_schema.migrations``; the CLI is ``python -m naip.kg_schema``.
"""

from naip.kg_schema._cypher import split_statements
from naip.kg_schema.objects import (
    ExistsConstraint,
    FulltextIndex,
    KeyConstraint,
    RangeIndex,
    Schema,
    SchemaObject,
    TextIndex,
    UniqueConstraint,
    VectorIndex,
)
from naip.kg_schema.plan import Change, SchemaConflict, SchemaDrift, SchemaPlan, apply, plan

__version__ = "0.1.0"

__all__ = [
    "Change",
    "ExistsConstraint",
    "FulltextIndex",
    "KeyConstraint",
    "RangeIndex",
    "Schema",
    "SchemaConflict",
    "SchemaDrift",
    "SchemaObject",
    "SchemaPlan",
    "TextIndex",
    "UniqueConstraint",
    "VectorIndex",
    "apply",
    "plan",
    "split_statements",
]
