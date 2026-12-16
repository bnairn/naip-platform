"""``python -m naip.kg_schema plan|apply|status|migrate|baseline``, for deploy steps, healthchecks and manual runs.

    python -m naip.kg_schema status   --migrations schema/        # exit 1 if anything is pending or modified
    python -m naip.kg_schema baseline --migrations schema/ --up-to 14
    python -m naip.kg_schema migrate  --migrations schema/
    python -m naip.kg_schema plan     --schema app.schema:SCHEMA  # exit 1 on drift, a missing object or a FAILED index
    python -m naip.kg_schema apply    --schema app.schema:SCHEMA

The client comes from naip-neo4j's ``get_client()`` (``NEO4J_URI``, ``NEO4J_USERNAME``, ``NEO4J_PASSWORD``,
``NEO4J_DATABASE``). Output names objects and migrations only.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Callable
from typing import Any

from naip.kg_schema import migrations as mig
from naip.kg_schema.objects import Schema
from naip.kg_schema.plan import SchemaConflict, SchemaDrift, SchemaPlan, apply, plan


def get_client() -> Any:
    from naip.neo4j import get_client as _get_client

    return _get_client()


def close_client() -> None:
    from naip.neo4j import close_all

    close_all()


def load_schema(spec: str) -> Schema:
    """``module:attribute`` naming a ``Schema``."""
    module_name, sep, attr = spec.partition(":")
    if not sep or not module_name or not attr:
        raise SystemExit(f"--schema must be module:attribute, not {spec!r}")
    schema = getattr(importlib.import_module(module_name), attr)
    if not isinstance(schema, Schema):
        raise SystemExit(f"--schema {spec} is a {type(schema).__name__}, not a naip.kg_schema.Schema")
    return schema


def _print_plan(p: SchemaPlan, out: Callable[[str], None]) -> None:
    for obj in p.missing:
        out(f"missing     {obj.name} ({obj.kind})")
    for c in p.changed:
        out(f"changed     {c.name}: {c.field} declared {c.declared}, live {c.live}")
    for name, state in sorted(p.not_online.items()):
        out(f"not online  {name} ({state})")
    for name in p.undeclared:
        out(f"undeclared  {name}")
    out(f"{len(p.present)} present, {len(p.missing)} missing, {len(p.changed)} changed, "
        f"{len(p.not_online)} not online, {len(p.undeclared)} undeclared")


def _print_status(st: mig.MigrationStatus, out: Callable[[str], None]) -> None:
    for m in st.pending:
        out(f"pending   {m.label}")
    for m in st.modified:
        out(f"modified  {m.label}")
    for version in st.unknown:
        out(f"unknown   {version:04d} (recorded, but no such migration)")
    out(f"{len(st.applied)} applied, {len(st.pending)} pending, {len(st.modified)} modified")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m naip.kg_schema", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name, help_ in (("plan", "compare the declared schema with the database (read-only)"),
                        ("apply", "create missing declared objects")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--schema", required=True, help="module:attribute naming a naip.kg_schema.Schema")
        if name == "apply":
            p.add_argument("--allow-drift", action="store_true", help="report changed objects and go on")
            p.add_argument("--wait", action="store_true", help="wait for new indexes to come online")
            p.add_argument("--timeout", type=int, default=300, help="seconds to wait with --wait (default 300)")
    for name, help_ in (("status", "list applied, pending and modified migrations (read-only)"),
                        ("migrate", "run pending migrations"),
                        ("baseline", "record migrations as applied without running them")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--migrations", required=True, help="directory of <version>_<name>.cypher files")
        if name == "migrate":
            p.add_argument("--allow-modified", action="store_true", help="accept edited applied migrations")
            p.add_argument("--dry-run", action="store_true", help="list what would run; run nothing")
        if name == "baseline":
            p.add_argument("--up-to", type=int, required=True, help="highest version to record")
    return parser


def run(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    client = get_client()
    if args.command == "plan":
        p = plan(client, load_schema(args.schema))
        _print_plan(p, out)
        return 0 if p.clean else 1
    if args.command == "apply":
        try:
            p = apply(client, load_schema(args.schema), allow_drift=args.allow_drift, wait=args.wait,
                      timeout_s=args.timeout)
        except (SchemaDrift, SchemaConflict) as exc:
            out(f"error: {exc}")
            return 1
        for obj in p.missing:
            out(f"created   {obj.name} ({obj.kind})")
        for c in p.changed:
            out(f"left      {c.name}: {c.field} declared {c.declared}, live {c.live}")
        out(f"{len(p.missing)} created")
        return 0
    migrations = mig.load_dir(args.migrations)
    if args.command == "status":
        st = mig.status(client, migrations)
        _print_status(st, out)
        return 0 if st.clean else 1
    if args.command == "migrate":
        try:
            ran = mig.migrate(client, migrations, allow_modified=args.allow_modified, dry_run=args.dry_run)
        except mig.MigrationModified as exc:
            out(f"error: {exc}")
            return 1
        verb = "would run" if args.dry_run else "applied"
        for m in ran:
            out(f"{verb}  {m.label}")
        out(f"{len(ran)} migration(s) {verb}")
        return 0
    recorded = mig.baseline(client, migrations, up_to=args.up_to)
    for m in recorded:
        out(f"recorded  {m.label}")
    out(f"{len(recorded)} migration(s) recorded as applied")
    return 0


def main(argv: list[str] | None = None) -> int:
    from neo4j.exceptions import Neo4jError

    args = build_parser().parse_args(argv)
    try:
        return run(args)
    except Neo4jError as exc:
        # Neo4j's message can quote a property value (a ConstraintValidationFailed names the duplicate), and
        # this output lands in deploy logs. Print the error's type and code only.
        print(f"error: {type(exc).__name__} ({exc.code})", file=sys.stderr)
        return 1
    finally:
        close_client()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
