#!/usr/bin/env python3
"""Tag naip packages and open downstream pin-bump PRs.

    python scripts/release.py detect-releases
    python scripts/release.py extract-changelog naip-llm
    python scripts/release.py bump-pin --package naip-llm --tag naip-llm-v0.2.2 --file pyproject.toml --inplace

detect-releases prints a JSON list of packages whose <name>-v<version> tag does not
exist yet, and writes GitHub Actions outputs when GITHUB_OUTPUT is set.
extract-changelog prints the matching changelog section (or a one-line fallback).
bump-pin rewrites a consumer pyproject.toml pin to a new tag, keeping the
subdirectory fragment and the surrounding formatting. A PyPI requirement
("naip-obs>=0.6.0,<0.7") becomes the range from the tag's version to the next
breaking one, so apps can move off URL pins one at a time (naip-platform#50).

cut-releases and propagate are the workflow entry points. They shell out to git,
gh, and uv; the pure helpers above are what the tests cover. propagate reads
NAIP_APP_TOKEN, the installation token minted in the workflow.
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

PLATFORM_REPO = "bnairn/naip-platform"
PLATFORM_MARK = "github.com/bnairn/naip-platform"
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[.-][0-9A-Za-z]+)*$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_HEADING_RE = re.compile(r"^##\s+\[?(?P<version>[^\s\]]+)\]?(?:\s.*)?$")
_GIT_TAG_RE = re.compile(
    rf"{re.escape(PLATFORM_MARK)}(?:\.git)?@(?P<tag>[^#?\s'\"]+)"
)
_ARCHIVE_TAG_RE = re.compile(
    rf"{re.escape(PLATFORM_MARK)}/archive/(?:refs/tags/)?(?P<tag>[^/\s'\"?#]+)\.(?:tar\.gz|zip)"
)
_TAG_KEY_RE = re.compile(r"""(?P<k>\btag\s*=\s*)(?P<q>['"])(?P<v>[^'"]+)(?P=q)""")
_REV_KEY_RE = re.compile(r"""(?P<k>\brev\s*=\s*)(?P<q>['"])(?P<v>[^'"]+)(?P=q)""")
_OUTPUT_DELIM = "NAIP_RELEASE_JSON"
_BOT_NAME = "github-actions[bot]"
_BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    path: str


@dataclass(frozen=True)
class Release:
    package: str
    version: str
    tag: str
    path: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "package": self.package,
            "version": self.version,
            "tag": self.tag,
            "path": self.path,
        }


@dataclass(frozen=True)
class Consumer:
    repo: str
    pyproject: str
    base: str = "main"


def validate_package(package: str) -> None:
    if not _PACKAGE_RE.fullmatch(package or ""):
        raise ValueError(f"invalid package name: {package!r}")


def validate_tag(tag: str) -> None:
    if not _TAG_RE.fullmatch(tag or ""):
        raise ValueError(f"invalid tag: {tag!r}")


def validate_version(version: str) -> None:
    if not _VERSION_RE.fullmatch(version or ""):
        raise ValueError(f"invalid version: {version!r}")


def release_for(package: str, version: str, path: str = "") -> Release:
    validate_package(package)
    validate_version(version)
    return Release(package=package, version=version, tag=f"{package}-v{version}", path=path)


def release_from_tag(package: str, tag: str, path: str = "", version: str | None = None) -> Release:
    validate_package(package)
    validate_tag(tag)
    prefix = f"{package}-v"
    if not tag.startswith(prefix):
        raise ValueError(f"tag {tag} does not start with {prefix}")
    parsed = tag[len(prefix) :]
    validate_version(parsed)
    if version is not None and version != parsed:
        raise ValueError(f"version {version} does not match tag {tag}")
    return Release(package=package, version=parsed, tag=tag, path=path)


def releases_from_json(raw: str) -> list[Release]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise TypeError("releases JSON must be a list")
    releases: list[Release] = []
    for item in data:
        if not isinstance(item, dict):
            raise TypeError("each release must be an object")
        releases.append(
            release_from_tag(
                str(item["package"]),
                str(item["tag"]),
                str(item.get("path") or ""),
                str(item["version"]) if item.get("version") else None,
            )
        )
    return releases


def discover_packages(root: Path) -> list[Package]:
    """Read name and version from every packages/naip-*/pyproject.toml."""
    base = root / "packages"
    if not base.is_dir():
        raise ValueError(f"no packages directory at {base}")
    found: list[Package] = []
    for pyproject in sorted(base.glob("naip-*/pyproject.toml")):
        try:
            project = tomllib_loads(pyproject.read_text(encoding="utf-8")).get("project") or {}
        except ValueError as exc:
            raise ValueError(f"{pyproject}: {exc}") from exc
        name = project.get("name")
        version = project.get("version")
        if not isinstance(name, str) or not isinstance(version, str):
            raise TypeError(f"{pyproject} is missing project.name or project.version")
        found.append(Package(name=name, version=version, path=pyproject.parent.relative_to(root).as_posix()))
    if not found:
        raise ValueError(f"no packages/naip-*/pyproject.toml under {root}")
    return found


def tomllib_loads(text: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"invalid TOML: {exc}") from exc


def untagged_releases(packages: list[Package], tags: set[str]) -> list[Release]:
    releases = []
    for package in packages:
        release = release_for(package.name, package.version, package.path)
        if release.tag not in tags:
            releases.append(release)
    return sorted(releases, key=lambda item: item.package)


def detect_releases(root: Path, tags: set[str] | None = None) -> list[Release]:
    return untagged_releases(discover_packages(root), git_tags(root) if tags is None else tags)


def github_output_block(releases: list[Release]) -> str:
    payload = json.dumps([item.to_dict() for item in releases], separators=(",", ":"))
    flag = "true" if releases else "false"
    return (
        f"has_releases={flag}\n"
        f"count={len(releases)}\n"
        f"releases<<{_OUTPUT_DELIM}\n"
        f"{payload}\n"
        f"{_OUTPUT_DELIM}\n"
    )


def write_github_output(releases: list[Release], path: str | None = None) -> None:
    destination = path if path is not None else os.environ.get("GITHUB_OUTPUT")
    if not destination:
        return
    with open(destination, "a", encoding="utf-8") as handle:
        handle.write(github_output_block(releases))


def extract_changelog(text: str, version: str, package: str) -> str:
    """Return the ## <version> section, or a one-line fallback when it is absent."""
    lines = text.splitlines()
    start = None
    for index, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if match and match.group("version") == version:
            start = index
            break
    if start is None:
        return fallback_notes(package, version)
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    return "\n".join(lines[start:end]).strip() + "\n"


def fallback_notes(package: str, version: str) -> str:
    return f"No changelog entry for {package} {version}.\n"


def changelog_notes(root: Path, release: Release) -> str:
    directory = Path(release.path) if release.path else Path("packages") / release.package
    path = root / directory / "CHANGELOG.md"
    if not path.is_file():
        return fallback_notes(release.package, release.version)
    return extract_changelog(path.read_text(encoding="utf-8"), release.version, release.package)


@functools.lru_cache(maxsize=32)
def _requirement_re(package: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?P<prefix>.*?(?<![A-Za-z0-9._-])){re.escape(package)}(?![A-Za-z0-9._-])"
        r"""(?P<extras>\[[^\]\n]*\])?(?P<gap>\s*@\s*)(?P<quote>['"]?)(?P<url>[^'"\s]+)"""
    )


@functools.lru_cache(maxsize=32)
def _table_re(package: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?P<prefix>.*?(?<![A-Za-z0-9._-])){re.escape(package)}(?![A-Za-z0-9._-])"
        rf"(?P<body>\s*=\s*\{{[^\n]*{re.escape(PLATFORM_MARK)}[^\n]*\}})"
    )


@functools.lru_cache(maxsize=32)
def _range_re(package: str) -> re.Pattern[str]:
    """A quoted PyPI requirement with a version specifier: "naip-obs>=0.6.0,<0.7" (NP-0017).

    The name must follow a quote, with no "#" before it on the line, so comments and URL pins don't
    match. The specifier stops at the closing quote or an environment marker (";"), which stay as they were.
    """
    return re.compile(
        rf"^(?P<prefix>[^#\n]*?['\"]\s*){re.escape(package)}(?![A-Za-z0-9._-])"
        r"""(?P<extras>\[[^\]\n]*\])?(?P<spec>\s*[<>=!~][^'";\n@]*)(?=['";])"""
    )


def version_range(version: str) -> str:
    """The requirement an app gets for a released version: this version up to the next breaking one.

    0.x versions break on the minor (0.6.0 -> ">=0.6.0,<0.7"); 1.0 and later on the major.
    """
    validate_version(version)
    major, minor = (int(part) for part in version.split(".")[:2])
    upper = f"0.{minor + 1}" if major == 0 else str(major + 1)
    return f">={version},<{upper}"


def _version_from_tag(package: str, tag: str) -> str | None:
    prefix = f"{package}-v"
    if not tag.startswith(prefix) or not _VERSION_RE.fullmatch(tag[len(prefix) :]):
        return None
    return tag[len(prefix) :]


def current_range_specs(content: str, package: str) -> list[str]:
    """The version specifiers of package's PyPI requirements, for example [">=0.6.0,<0.7"]."""
    validate_package(package)
    return [m.group("spec").strip() for line in content.splitlines() for m in _range_re(package).finditer(line)]


def tag_in_url(url: str) -> str | None:
    if PLATFORM_MARK not in url:
        return None
    match = _GIT_TAG_RE.search(url) or _ARCHIVE_TAG_RE.search(url)
    if match is None:
        return None
    return match.group("tag")


def replace_platform_tag(url: str, new_tag: str) -> str:
    """Replace the tag in a naip-platform git or archive URL. Other URLs pass through."""
    if PLATFORM_MARK not in url:
        return url
    match = _GIT_TAG_RE.search(url) or _ARCHIVE_TAG_RE.search(url)
    if match is None or match.group("tag") == new_tag:
        return url
    start, end = match.span("tag")
    return url[:start] + new_tag + url[end:]


def _replace_table_key(body: str, pattern: re.Pattern[str], new_tag: str) -> str:
    def repl(match: re.Match[str]) -> str:
        if match.group("v") == new_tag:
            return match.group(0)
        return f"{match.group('k')}{match.group('q')}{new_tag}{match.group('q')}"

    return pattern.sub(repl, body, count=1)


def replace_table_body(body: str, new_tag: str) -> str:
    if _TAG_KEY_RE.search(body):
        return _replace_table_key(body, _TAG_KEY_RE, new_tag)
    if _REV_KEY_RE.search(body):
        return _replace_table_key(body, _REV_KEY_RE, new_tag)
    return body


def tag_in_table(body: str) -> str | None:
    match = _TAG_KEY_RE.search(body) or _REV_KEY_RE.search(body)
    if match is None:
        return None
    return match.group("v")


def _rewrite_line(line: str, package: str, new_tag: str) -> str:
    def repl_url(match: re.Match[str]) -> str:
        url = replace_platform_tag(match.group("url"), new_tag)
        if url == match.group("url"):
            return match.group(0)
        extras = match.group("extras") or ""
        quote = match.group("quote") or ""
        return f"{match.group('prefix')}{package}{extras}{match.group('gap')}{quote}{url}"

    def repl_table(match: re.Match[str]) -> str:
        body = replace_table_body(match.group("body"), new_tag)
        if body == match.group("body"):
            return match.group(0)
        return f"{match.group('prefix')}{package}{body}"

    version = _version_from_tag(package, new_tag)

    def repl_range(match: re.Match[str]) -> str:
        spec = match.group("spec")
        if version is None or spec.strip() == version_range(version):
            return match.group(0)
        lead = spec[: len(spec) - len(spec.lstrip())]
        trail = spec[len(spec.rstrip()) :]
        extras = match.group("extras") or ""
        return f"{match.group('prefix')}{package}{extras}{lead}{version_range(version)}{trail}"

    line = _requirement_re(package).sub(repl_url, line)
    line = _range_re(package).sub(repl_range, line)
    return _table_re(package).sub(repl_table, line)


def bump_pin(content: str, package: str, tag: str) -> tuple[str, bool]:
    """Point package's naip-platform pin at tag. Return (content, changed).

    Archive URLs and git+https pins are updated in place. The subdirectory
    fragment, extras, quotes, and spacing stay as they were. A PyPI requirement
    with a version specifier ("naip-obs>=0.6.0,<0.7") becomes version_range() of
    the tag's version; extras and environment markers stay. A pin that already
    uses tag is left byte-for-byte unchanged.
    """
    validate_package(package)
    validate_tag(tag)
    pieces: list[str] = []
    for part in content.splitlines(keepends=True):
        ending = ""
        line = part
        if line.endswith("\r\n"):
            line, ending = line[:-2], "\r\n"
        elif line.endswith(("\n", "\r")):
            line, ending = line[:-1], line[-1]
        pieces.append(_rewrite_line(line, package, tag) + ending)
    updated = "".join(pieces)
    return updated, updated != content


def bump_releases(content: str, releases: list[Release]) -> tuple[str, bool]:
    changed = False
    for release in releases:
        content, did = bump_pin(content, release.package, release.tag)
        changed = changed or did
    return content, changed


def current_pin_tags(content: str, package: str) -> list[str]:
    validate_package(package)
    found: list[str] = []
    for line in content.splitlines():
        for match in _requirement_re(package).finditer(line):
            tag = tag_in_url(match.group("url"))
            if tag:
                found.append(tag)
        for match in _table_re(package).finditer(line):
            tag = tag_in_table(match.group("body"))
            if tag:
                found.append(tag)
    return found


def applicable_releases(content: str, releases: list[Release]) -> tuple[list[Release], list[str]]:
    """Split releases into those this pyproject should bump, and skip reasons."""
    selected: list[Release] = []
    skipped: list[str] = []
    for release in releases:
        tags = current_pin_tags(content, release.package)
        specs = current_range_specs(content, release.package)
        if not tags and not specs:
            skipped.append(f"does not pin {release.package}")
        elif all(tag == release.tag for tag in tags) and all(s == version_range(release.version) for s in specs):
            skipped.append(f"{release.package} already at {release.tag}")
        else:
            selected.append(release)
    return selected, skipped


_NAIP_REQ_RE = re.compile(r"^\s*(naip-[a-z0-9][a-z0-9-]*)", re.IGNORECASE)


def naip_dependencies(root: Path) -> dict[str, tuple[str, list[str]]]:
    """Each workspace package's version and the naip-* packages it requires at runtime."""
    found: dict[str, tuple[str, list[str]]] = {}
    for package in discover_packages(root):
        project = tomllib_loads((root / package.path / "pyproject.toml").read_text(encoding="utf-8")).get("project") or {}
        deps = [m.group(1).lower() for d in project.get("dependencies") or [] if (m := _NAIP_REQ_RE.match(d))]
        found[package.name] = (package.version, deps)
    return found


def required_naip(packages: list[str], meta: dict[str, tuple[str, list[str]]]) -> list[str]:
    """Every naip-* package the given packages need, directly or through each other."""
    seen: set[str] = set()
    todo = [dep for p in packages for dep in meta.get(p, ("", []))[1]]
    while todo:
        dep = todo.pop()
        if dep not in seen:
            seen.add(dep)
            todo.extend(meta.get(dep, ("", []))[1])
    return sorted(seen)


def add_missing_pins(
    content: str, releases: list[Release], meta: dict[str, tuple[str, list[str]]], tags: set[str]
) -> tuple[str, list[Release]]:
    """Pin every naip-* package the released packages need that this pyproject doesn't pin yet.

    The apps install naip packages from tag archives, never from PyPI, so each one must be listed
    directly: a dependency only a naip package declares would otherwise be looked up on PyPI. The new
    line copies the format of a released package's pin (quotes, indentation, archive or git URL) and
    goes just before it. Anything this can't do safely raises, so the consumer fails loudly instead of
    getting a PR that can't lock.

    A consumer that requires the released packages from PyPI ("naip-obs>=0.6.0,<0.7", NP-0017) needs
    nothing added: PyPI resolves their naip dependencies like any other.
    """
    added: list[Release] = []
    missing = [
        d
        for d in required_naip([r.package for r in releases], meta)
        if not current_pin_tags(content, d) and not current_range_specs(content, d)
    ]
    if not missing:
        return content, added
    if not any(current_pin_tags(content, r.package) for r in releases) and any(
        current_range_specs(content, r.package) for r in releases
    ):
        return content, added
    lines = content.splitlines(keepends=True)
    anchor_index, anchor_match, anchor_pkg = None, None, ""
    for release in releases:
        for i, line in enumerate(lines):
            match = _requirement_re(release.package).search(line)
            if match and tag_in_url(match.group("url")):
                anchor_index, anchor_match, anchor_pkg = i, match, release.package
                break
        if anchor_match:
            break
    if anchor_match is None or anchor_index is None:
        raise RuntimeError(f"can't find a URL pin to copy; add {', '.join(missing)} by hand")
    line = lines[anchor_index]
    indent = line[: len(line) - len(line.lstrip())]
    quote = anchor_match.group("prefix")[-1:] if anchor_match.group("prefix")[-1:] in ("'", '"') else ""
    if not quote or line.strip()[1:].split("@")[0].strip().split("[")[0] != anchor_pkg:
        raise RuntimeError(f"{anchor_pkg}'s pin isn't one quoted item per line; add {', '.join(missing)} by hand")
    url = anchor_match.group("url")
    if f"subdirectory=packages/{anchor_pkg}" not in url:
        raise RuntimeError(f"{anchor_pkg}'s pin has no subdirectory fragment; add {', '.join(missing)} by hand")
    ending = "\r\n" if line.endswith("\r\n") else "\n"
    new_lines = []
    for dep in missing:
        if dep not in meta:
            raise RuntimeError(f"{dep} is not a package in this workspace")
        release = release_for(dep, meta[dep][0], f"packages/{dep}")
        if release.tag not in tags:
            raise RuntimeError(f"{dep} {release.version} has no tag {release.tag}; release it before its dependents")
        dep_url = replace_platform_tag(url, release.tag).replace(f"packages/{anchor_pkg}", f"packages/{dep}")
        new_lines.append(f"{indent}{quote}{dep} @ {dep_url}{quote},{ending}")
        added.append(release)
    updated = "".join(lines[:anchor_index] + new_lines + lines[anchor_index:])
    tomllib_loads(updated)  # raises ValueError if the insert broke the file
    return updated, added


def branch_name(releases: list[Release]) -> str:
    ordered = sorted(releases, key=lambda item: (item.package, item.version))
    if len(ordered) == 1:
        release = ordered[0]
        return f"chore/bump-{release.package}-{release.version}"
    joined = "+".join(f"{item.package}-{item.version}" for item in ordered)
    return f"chore/bump-{joined}"


def commit_message(releases: list[Release]) -> str:
    ordered = sorted(releases, key=lambda item: item.package)
    if len(ordered) == 1:
        release = ordered[0]
        return f"chore: bump {release.package} to {release.version}\n\nPin {release.tag}."
    summary = ", ".join(f"{item.package} to {item.version}" for item in ordered)
    pins = ", ".join(item.tag for item in ordered)
    return f"chore: bump {summary}\n\nPin {pins}."


def render_pr_body(releases: list[Release], notes: dict[str, str]) -> str:
    blocks = []
    for release in sorted(releases, key=lambda item: item.package):
        url = f"https://github.com/{PLATFORM_REPO}/releases/tag/{release.tag}"
        body = notes.get(release.package, fallback_notes(release.package, release.version)).rstrip()
        blocks.append(f"Bump `{release.package}` to [`{release.tag}`]({url}).\n\n## Changelog\n\n{body}\n")
    return "\n".join(blocks)


def _validate_repo(repo: str) -> None:
    if not _REPO_RE.fullmatch(repo or ""):
        raise ValueError(f"invalid repo: {repo!r}")
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ValueError(f"invalid repo: {repo!r}")


def _validate_relpath(value: str) -> None:
    path = Path(value)
    if not value or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"invalid pyproject path: {value!r}")


def _validate_branch(value: str) -> None:
    if not value or not _BRANCH_RE.fullmatch(value) or ".." in Path(value).parts:
        raise ValueError(f"invalid branch: {value!r}")


def load_consumers(path: Path) -> list[Consumer]:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data.get("consumers")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"{path} has no consumers")
    consumers: list[Consumer] = []
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError(f"consumer entry in {path} must be an object")
        repo = str(row["repo"])
        pyproject = str(row["pyproject"])
        base = str(row.get("base") or "main")
        _validate_repo(repo)
        _validate_relpath(pyproject)
        _validate_branch(base)
        consumers.append(Consumer(repo=repo, pyproject=pyproject, base=base))
    return consumers


def filter_consumers(consumers: list[Consumer], repos: list[str] | None) -> list[Consumer]:
    if not repos:
        return list(consumers)
    selected: list[Consumer] = []
    known = {item.repo: item for item in consumers}
    for repo in repos:
        if repo not in known:
            listed = ", ".join(item.repo for item in consumers)
            raise ValueError(f"unknown consumer {repo!r}; known: {listed}")
        selected.append(known[repo])
    return selected


def run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, check=False)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        rendered = " ".join(cmd)
        raise RuntimeError(f"command failed ({result.returncode}): {rendered}\n{detail}")
    return result


def _parse_tag_ref(ref: str) -> str | None:
    prefix = "refs/tags/"
    if not ref.startswith(prefix):
        return None
    name = ref[len(prefix) :].removesuffix("^{}")
    return name or None


def local_tags(root: Path) -> set[str]:
    result = run(["git", "tag", "--list"], cwd=root)
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def remote_tags(root: Path) -> set[str]:
    result = run(["git", "ls-remote", "--tags", "origin"], cwd=root, check=False)
    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        print(f"warning: git ls-remote --tags origin failed; using local tags only ({detail})", file=sys.stderr)
        return set()
    tags: set[str] = set()
    for line in result.stdout.splitlines():
        try:
            ref = line.split("\t", 1)[1]
        except IndexError:
            continue
        name = _parse_tag_ref(ref.strip())
        if name:
            tags.add(name)
    return tags


def git_tags(root: Path) -> set[str]:
    return local_tags(root) | remote_tags(root)


def tag_commit(root: Path, tag: str) -> str | None:
    result = run(["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{}}"], cwd=root, check=False)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def head_sha(root: Path) -> str:
    return run(["git", "rev-parse", "HEAD"], cwd=root).stdout.strip()


def release_exists(tag: str, root: Path) -> bool:
    result = run(["gh", "release", "view", tag], cwd=root, check=False)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    detail = (result.stderr or result.stdout or "").strip()
    raise RuntimeError(f"gh release view {tag} failed ({result.returncode}): {detail}")


def publish_release(root: Path, release: Release, sha: str, *, dry_run: bool) -> bool:
    """Create a lightweight tag and GitHub Release. Return True when one is published.

    An existing tag is never moved. When the tag and the GitHub Release both
    already exist, this is a no-op.
    """
    on_remote = release.tag in remote_tags(root)
    local_sha = tag_commit(root, release.tag)
    if local_sha and local_sha != sha and not on_remote:
        raise RuntimeError(f"{release.tag} already points at {local_sha}, not {sha}; refusing to move it")
    if dry_run:
        if on_remote or local_sha:
            print(f"dry run: {release.tag} already exists")
            return False
        print(f"dry run: would tag {release.tag} at {sha[:12]} and publish a GitHub Release")
        return True
    if not on_remote:
        if local_sha is None:
            # Lightweight tag: no -a, -s, or message.
            run(["git", "tag", release.tag, sha], cwd=root)
        run(["git", "push", "origin", f"refs/tags/{release.tag}"], cwd=root)
    if release_exists(release.tag, root):
        print(f"{release.tag} already published")
        return False
    notes = changelog_notes(root, release)
    with tempfile.TemporaryDirectory(prefix="naip-notes-") as tmp:
        notes_path = Path(tmp) / "notes.md"
        notes_path.write_text(notes, encoding="utf-8")
        run(
            [
                "gh",
                "release",
                "create",
                release.tag,
                "--title",
                f"{release.package} {release.version}",
                "--notes-file",
                str(notes_path),
                "--target",
                sha,
                "--verify-tag",
            ],
            cwd=root,
        )
    print(f"published {release.tag}")
    return True


def cut_releases(root: Path, releases: list[Release], *, dry_run: bool = False, sha: str | None = None) -> list[str]:
    packages = {item.name: item for item in discover_packages(root)}
    target = sha or head_sha(root)
    published: list[str] = []
    for raw in releases:
        current = packages.get(raw.package)
        if current is None:
            raise RuntimeError(f"{raw.package} is not in packages/naip-*")
        if current.version != raw.version:
            raise RuntimeError(f"{raw.package} on HEAD is {current.version}, not {raw.version}")
        release = Release(raw.package, raw.version, raw.tag, current.path)
        if publish_release(root, release, target, dry_run=dry_run):
            published.append(release.tag)
    if not published:
        print("no releases to publish")
    return published


def write_askpass(directory: Path) -> Path:
    path = directory / "git-askpass.sh"
    path.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  *[Uu]sername*) printf '%s\\n' 'x-access-token' ;;\n"
        "  *) printf '%s\\n' \"$NAIP_APP_TOKEN\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(0o700)
    return path


def propagate_env(token: str, askpass: Path) -> dict[str, str]:
    env = os.environ.copy()
    # git and gh authenticate with the installation token. Do not forward a PAT.
    env.pop("NAIP_RELEASE_PAT", None)
    env["NAIP_APP_TOKEN"] = token
    env["GH_TOKEN"] = token
    env["GITHUB_TOKEN"] = token
    env["GIT_ASKPASS"] = str(askpass)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def push_branch(dest: Path, branch: str, env: dict[str, str]) -> None:
    listed = run(["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"], cwd=dest, env=env)
    if listed.stdout.strip():
        run(
            ["git", "fetch", "--depth", "1", "origin", f"refs/heads/{branch}:refs/remotes/origin/{branch}"],
            cwd=dest,
            env=env,
        )
        run(["git", "push", "--force-with-lease", "-u", "origin", f"HEAD:refs/heads/{branch}"], cwd=dest, env=env)
    else:
        run(["git", "push", "-u", "origin", f"HEAD:refs/heads/{branch}"], cwd=dest, env=env)


def upsert_pr(dest: Path, consumer: Consumer, releases: list[Release], notes: dict[str, str], env: dict[str, str]) -> None:
    title = commit_message(releases).splitlines()[0]
    body_path = dest / ".git" / "naip-pr-body.md"
    body_path.write_text(render_pr_body(releases, notes), encoding="utf-8")
    # Name the branch explicitly. gh stopped inferring it from the checkout: the branch is pushed as
    # HEAD:refs/heads/<branch>, so the local branch name differs, and `gh pr create` aborted with "you must
    # first push the current branch" for every consumer on the 2026-12-15 release (run 49624460929).
    branch = branch_name(releases)
    view = run(["gh", "pr", "view", branch, "--json", "number,url"], cwd=dest, env=env, check=False)
    if view.returncode == 0:
        payload = json.loads(view.stdout)
        run(
            ["gh", "pr", "edit", str(payload["number"]), "--title", title, "--body-file", str(body_path)],
            cwd=dest,
            env=env,
        )
        print(f"{consumer.repo}: updated {payload.get('url') or payload['number']}")
        return
    stderr = (view.stderr or "").lower()
    if view.returncode != 1 or "no pull request" not in stderr:
        detail = (view.stderr or view.stdout or "").strip()
        raise RuntimeError(detail or f"gh pr view failed ({view.returncode})")
    created = run(
        ["gh", "pr", "create", "--base", consumer.base, "--head", branch, "--title", title,
         "--body-file", str(body_path)],
        cwd=dest,
        env=env,
    )
    print(created.stdout.strip() or f"{consumer.repo}: opened PR for {branch}")


def propagate_consumer(
    consumer: Consumer,
    releases: list[Release],
    notes: dict[str, str],
    *,
    dry_run: bool,
    env: dict[str, str],
    work: Path,
    meta: dict[str, tuple[str, list[str]]] | None = None,
    tags: set[str] | None = None,
) -> None:
    dest = work / consumer.repo.replace("/", "__")
    print(f"clone {consumer.repo} ({consumer.base})")
    run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            consumer.base,
            f"https://github.com/{consumer.repo}.git",
            str(dest),
        ],
        env=env,
    )
    pyproject = dest / consumer.pyproject
    if not pyproject.is_file():
        raise RuntimeError(f"missing {consumer.pyproject}")
    content = pyproject.read_text(encoding="utf-8")
    selected, skipped = applicable_releases(content, releases)
    for reason in skipped:
        print(f"{consumer.repo}: {reason}")
    if not selected:
        print(f"{consumer.repo}: nothing to bump")
        return
    updated, changed = bump_releases(content, selected)
    if not changed:
        print(f"{consumer.repo}: pins already current")
        return
    if meta is not None:
        updated, added = add_missing_pins(updated, selected, meta, tags or set())
        for release in added:
            print(f"{consumer.repo}: adds {release.tag}, which a bumped package now needs")
        selected = selected + added
    branch = branch_name(selected)
    run(["git", "checkout", "-B", branch], cwd=dest, env=env)
    pyproject.write_text(updated, encoding="utf-8")
    print(f"{consumer.repo}: uv lock in {pyproject.parent.relative_to(dest).as_posix() or '.'}")
    run(["uv", "lock"], cwd=pyproject.parent, env=env)
    diff = run(["git", "diff", "--", consumer.pyproject], cwd=dest, env=env)
    stat = run(["git", "diff", "--stat"], cwd=dest, env=env)
    if stat.stdout.strip():
        print(stat.stdout.strip())
    if diff.stdout.strip():
        print(diff.stdout.rstrip())
    if dry_run:
        print(f"{consumer.repo}: dry run, not pushing {branch}")
        return
    paths = [consumer.pyproject]
    lock = pyproject.parent / "uv.lock"
    if lock.is_file():
        paths.append(lock.relative_to(dest).as_posix())
    run(["git", "add", "--", *paths], cwd=dest, env=env)
    staged = run(["git", "diff", "--cached", "--quiet"], cwd=dest, env=env, check=False)
    if staged.returncode == 0:
        print(f"{consumer.repo}: no changes to commit")
        return
    if staged.returncode != 1:
        detail = (staged.stderr or staged.stdout or "").strip()
        raise RuntimeError(detail or f"git diff failed ({staged.returncode})")
    run(
        ["git", "-c", f"user.name={_BOT_NAME}", "-c", f"user.email={_BOT_EMAIL}", "commit", "-m", commit_message(selected)],
        cwd=dest,
        env=env,
    )
    push_branch(dest, branch, env)
    upsert_pr(dest, consumer, selected, notes, env)


def propagate(
    root: Path,
    releases: list[Release],
    *,
    consumers_path: Path,
    repos: list[str] | None,
    dry_run: bool,
    token: str,
) -> int:
    if not token.strip():
        raise RuntimeError("NAIP_APP_TOKEN is empty")
    consumers = filter_consumers(load_consumers(consumers_path), repos)
    if not releases:
        print("no releases to propagate")
        return 0
    meta = naip_dependencies(root)
    tags = git_tags(root)
    notes = {release.package: changelog_notes(root, release) for release in releases}
    notes.update({
        name: changelog_notes(root, release_for(name, version, f"packages/{name}"))
        for name, (version, _deps) in meta.items() if name not in notes
    })
    failures: list[str] = []
    with tempfile.TemporaryDirectory(prefix="naip-propagate-") as tmp:
        work = Path(tmp)
        env = propagate_env(token, write_askpass(work))
        for consumer in consumers:
            try:
                propagate_consumer(consumer, releases, notes, dry_run=dry_run, env=env, work=work, meta=meta, tags=tags)
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"error: {consumer.repo}: {exc}", file=sys.stderr)
                failures.append(consumer.repo)
    if failures:
        print(f"propagation failed for: {', '.join(failures)}", file=sys.stderr)
        return 1
    return 0


def _root(value: str | None) -> Path:
    return Path(value or ".").resolve()


def _as_bool(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes"}


def _split_repos(value: str | None) -> list[str] | None:
    if value is None:
        return None
    repos = [part.strip() for part in value.split(",") if part.strip()]
    return repos or None


def _releases_for_command(args: argparse.Namespace) -> list[Release]:
    raw = getattr(args, "releases", None)
    releases_file = getattr(args, "releases_file", None)
    if releases_file:
        raw = Path(releases_file).read_text(encoding="utf-8")
    if not raw:
        raw = os.environ.get("RELEASES_JSON", "").strip() or None
    if raw:
        return releases_from_json(raw)
    package = getattr(args, "package", None) or os.environ.get("PACKAGE", "")
    tag = getattr(args, "tag", None) or os.environ.get("TAG", "")
    if package or tag:
        if not package or not tag:
            raise ValueError("pass both --package and --tag")
        return [release_from_tag(package, tag)]
    raise ValueError("pass --releases or --package and --tag")


def cmd_detect(args: argparse.Namespace) -> int:
    root = _root(args.root)
    releases = detect_releases(root)
    if releases:
        summary = ", ".join(f"{item.package} {item.version}" for item in releases)
        print(f"untagged {len(releases)}: {summary}", file=sys.stderr)
    else:
        print("no untagged packages", file=sys.stderr)
    json.dump([item.to_dict() for item in releases], sys.stdout, indent=2)
    sys.stdout.write("\n")
    write_github_output(releases)
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    root = _root(args.root)
    packages = {item.name: item for item in discover_packages(root)}
    package = packages.get(args.package)
    if package is None:
        raise ValueError(f"unknown package {args.package!r}")
    version = args.version or package.version
    validate_version(version)
    sys.stdout.write(changelog_notes(root, release_for(package.name, version, package.path)))
    return 0


def cmd_bump(args: argparse.Namespace) -> int:
    if args.file:
        content = Path(args.file).read_text(encoding="utf-8")
    else:
        content = sys.stdin.read()
    updated, changed = bump_pin(content, args.package, args.tag)
    if args.inplace:
        if not args.file:
            raise ValueError("--inplace requires --file")
        if changed:
            Path(args.file).write_text(updated, encoding="utf-8")
        print(f"changed={'true' if changed else 'false'}")
        return 0
    sys.stdout.write(updated)
    print(f"changed={'true' if changed else 'false'}", file=sys.stderr)
    return 0


def cmd_cut(args: argparse.Namespace) -> int:
    root = _root(args.root)
    releases = _releases_for_command(args)
    dry_run = bool(args.dry_run) or _as_bool(os.environ.get("DRY_RUN"))
    cut_releases(root, releases, dry_run=dry_run, sha=args.sha)
    return 0


def cmd_propagate(args: argparse.Namespace) -> int:
    root = _root(args.root)
    releases = _releases_for_command(args)
    consumers_path = Path(args.consumers) if args.consumers else root / "releases" / "consumers.json"
    repos = _split_repos(args.repos if args.repos is not None else os.environ.get("REPOS"))
    dry_run = bool(args.dry_run) or _as_bool(os.environ.get("DRY_RUN"))
    token = os.environ.get("NAIP_APP_TOKEN", "")
    return propagate(root, releases, consumers_path=consumers_path, repos=repos, dry_run=dry_run, token=token)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    detect = sub.add_parser("detect-releases", help="list package versions that have no git tag yet")
    detect.add_argument("--root", help="repository root (default: .)")
    detect.set_defaults(func=cmd_detect)

    extract = sub.add_parser("extract-changelog", help="print the changelog section for a package version")
    extract.add_argument("package")
    extract.add_argument("--version", help="version to extract (default: version in pyproject.toml)")
    extract.add_argument("--root", help="repository root (default: .)")
    extract.set_defaults(func=cmd_extract)

    bump = sub.add_parser("bump-pin", help="rewrite a naip-platform pin in a pyproject.toml")
    bump.add_argument("--package", required=True)
    bump.add_argument("--tag", required=True)
    bump.add_argument("--file", help="pyproject.toml to read (default: stdin)")
    bump.add_argument("--inplace", action="store_true", help="write the file and print changed=true|false")
    bump.set_defaults(func=cmd_bump)

    cut = sub.add_parser("cut-releases", help="create lightweight tags and GitHub Releases")
    cut.add_argument("--root", help="repository root (default: .)")
    cut.add_argument("--releases", help="JSON list of releases (default: RELEASES_JSON)")
    cut.add_argument("--releases-file")
    cut.add_argument("--sha", help="commit to tag (default: HEAD)")
    cut.add_argument("--dry-run", action="store_true")
    cut.set_defaults(func=cmd_cut)

    propagate = sub.add_parser("propagate", help="open pin-bump PRs on consumer repositories")
    propagate.add_argument("--root", help="naip-platform checkout (default: .)")
    propagate.add_argument("--consumers", help="consumer manifest (default: releases/consumers.json)")
    propagate.add_argument("--releases", help="JSON list of releases (default: RELEASES_JSON)")
    propagate.add_argument("--releases-file")
    propagate.add_argument("--package", help="single package, with --tag (or PACKAGE)")
    propagate.add_argument("--tag", help="single tag (or TAG)")
    propagate.add_argument("--repos", help="comma-separated owner/name subset (or REPOS)")
    propagate.add_argument("--dry-run", action="store_true")
    propagate.set_defaults(func=cmd_propagate)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
