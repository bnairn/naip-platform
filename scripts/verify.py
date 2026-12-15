#!/usr/bin/env python3
"""Check the release metadata before anything is tagged.

    python3 scripts/verify.py [--root .]

Prints one line per problem and exits 1 if there are any:

- every packages/naip-*/pyproject.toml version has a `## <version>` heading in that package's CHANGELOG.md
  (release.yml would otherwise publish "No changelog entry" as the release notes);
- the root uv.lock lists each workspace member at the version in its pyproject.toml, and no member that
  is gone from packages/;
- releases/consumers.json loads the way propagate-pins.yml loads it, with no repo listed twice;
- every naip-* requirement of a package names a package in this workspace. The apps install naip packages
  from PyPI, so a misspelt naip-* name would resolve to whatever (if anything) PyPI has under that name.

Standard library only: release.yml runs the scripts with the runner's python3.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

try:
    from scripts.release import _HEADING_RE, discover_packages, load_consumers, tomllib_loads
except ImportError:  # run as `python3 scripts/verify.py`: scripts/ is on sys.path, the repo root is not
    from release import _HEADING_RE, discover_packages, load_consumers, tomllib_loads

ROOT = Path(__file__).resolve().parents[1]
_NAIP_REQ_RE = re.compile(r"^\s*(naip-[a-z0-9][a-z0-9-]*)", re.IGNORECASE)


def naip_dependencies(root: Path) -> dict[str, tuple[str, list[str]]]:
    """Each workspace package's version and the naip-* packages it requires at runtime."""
    found: dict[str, tuple[str, list[str]]] = {}
    for package in discover_packages(root):
        project = tomllib_loads((root / package.path / "pyproject.toml").read_text(encoding="utf-8")).get("project") or {}
        deps = [m.group(1).lower() for d in project.get("dependencies") or [] if (m := _NAIP_REQ_RE.match(d))]
        found[package.name] = (package.version, deps)
    return found


def changelog_problems(root: Path) -> list[str]:
    problems: list[str] = []
    for package in discover_packages(root):
        path = root / package.path / "CHANGELOG.md"
        if not path.is_file():
            problems.append(f"{package.path}: no CHANGELOG.md")
            continue
        headings = {
            match.group("version")
            for line in path.read_text(encoding="utf-8").splitlines()
            if (match := _HEADING_RE.match(line))
        }
        if package.version not in headings:
            problems.append(
                f"{package.path}/CHANGELOG.md: no '## {package.version}' heading for {package.name} {package.version}"
            )
    return problems


def lock_problems(root: Path) -> list[str]:
    path = root / "uv.lock"
    if not path.is_file():
        return ["uv.lock is missing"]
    try:
        lock = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        return [f"uv.lock: invalid TOML: {exc}"]
    members: dict[str, str] = {}
    for entry in lock.get("package") or []:
        source = entry.get("source") or {}
        editable = source.get("editable")
        if isinstance(editable, str) and editable.startswith("packages/"):
            members[str(entry.get("name"))] = str(entry.get("version"))
    problems: list[str] = []
    packages = discover_packages(root)
    for package in packages:
        locked = members.get(package.name)
        if locked is None:
            problems.append(f"uv.lock: workspace member {package.name} is missing (run `uv lock`)")
        elif locked != package.version:
            problems.append(
                f"uv.lock: {package.name} is {locked}, but {package.path}/pyproject.toml says {package.version}"
                " (run `uv lock`)"
            )
    for name in sorted(set(members) - {package.name for package in packages}):
        problems.append(f"uv.lock: lists workspace member {name}, which is not under packages/ (run `uv lock`)")
    return problems


def consumer_problems(root: Path) -> list[str]:
    path = root / "releases" / "consumers.json"
    if not path.is_file():
        return ["releases/consumers.json is missing"]
    try:
        consumers = load_consumers(path)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        detail = f"missing key {exc}" if isinstance(exc, KeyError) else str(exc)
        if isinstance(exc, json.JSONDecodeError):
            detail = f"invalid JSON: {exc}"
        return [f"releases/consumers.json: {detail}"]
    problems: list[str] = []
    seen: set[str] = set()
    for consumer in consumers:
        if consumer.repo in seen:
            problems.append(f"releases/consumers.json: {consumer.repo} is listed twice")
        seen.add(consumer.repo)
    return problems


def dependency_problems(root: Path) -> list[str]:
    meta = naip_dependencies(root)
    return [
        f"packages/{name}/pyproject.toml: requires {dep}, which is not a package in this workspace"
        for name, (_version, deps) in sorted(meta.items()) for dep in deps if dep not in meta
    ]


def verify(root: Path = ROOT) -> list[str]:
    """Return every release-metadata problem under root; an empty list means it is consistent."""
    try:
        discover_packages(root)
    except (TypeError, ValueError) as exc:
        return [f"packages: {exc}"]
    return changelog_problems(root) + lock_problems(root) + consumer_problems(root) + dependency_problems(root)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="verify.py", description=__doc__.splitlines()[0])
    parser.add_argument("--root", help="repository root (default: this checkout)")
    args = parser.parse_args(argv)
    problems = verify(Path(args.root).resolve() if args.root else ROOT)
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    if problems:
        return 1
    print("release metadata ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
