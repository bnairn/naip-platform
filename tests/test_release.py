"""Release helper: untagged packages, changelog sections, consumer pin bumps."""

import json
import os
import subprocess
from pathlib import Path

import pytest

import scripts.release as rel

ROOT = Path(__file__).resolve().parents[1]

ARCHIVE = (
    "https://github.com/bnairn/naip-platform/archive/refs/tags/{tag}.tar.gz#subdirectory=packages/{pkg}"
)
GIT_PIN = "git+https://github.com/bnairn/naip-platform.git@{tag}#subdirectory=packages/{pkg}"


def git(repo: Path | None, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cwd = repo if repo is not None and repo.exists() else None
    result = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=False)
    if check and result.returncode != 0:
        raise AssertionError(f"git {args} failed\n{result.stderr}")
    return result


def init_bare(path: Path) -> None:
    git(None, "init", "--bare", "-b", "main", str(path))


def init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "main")
    git(path, "config", "user.email", "release-test@example.com")
    git(path, "config", "user.name", "Release Test")
    git(path, "config", "commit.gpgsign", "false")
    git(path, "config", "tag.gpgsign", "false")


def write_package(repo: Path, name: str, version: str, changelog: str | None = None) -> None:
    directory = repo / "packages" / name
    directory.mkdir(parents=True)
    (directory / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    if changelog is not None:
        (directory / "CHANGELOG.md").write_text(changelog, encoding="utf-8")


def commit_all(repo: Path, message: str = "init") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize(
    ("before", "package", "tag", "after"),
    [
        (
            '    "naip-llm @ '
            + ARCHIVE.format(tag="naip-llm-v0.2.1", pkg="naip-llm")
            + '",\n',
            "naip-llm",
            "naip-llm-v0.2.2",
            '    "naip-llm @ '
            + ARCHIVE.format(tag="naip-llm-v0.2.2", pkg="naip-llm")
            + '",\n',
        ),
        (
            '"naip-obs @ https://github.com/bnairn/naip-platform/archive/refs/tags/'
            + 'naip-obs-v0.4.0.zip#subdirectory=packages/naip-obs"\n',
            "naip-obs",
            "naip-obs-v0.5.0",
            '"naip-obs @ https://github.com/bnairn/naip-platform/archive/refs/tags/'
            + 'naip-obs-v0.5.0.zip#subdirectory=packages/naip-obs"\n',
        ),
        (
            "naip-cost @ https://github.com/bnairn/naip-platform/archive/naip-cost-v0.1.0.tar.gz"
            + "#subdirectory=packages/naip-cost\n",
            "naip-cost",
            "naip-cost-v0.2.0",
            "naip-cost @ https://github.com/bnairn/naip-platform/archive/naip-cost-v0.2.0.tar.gz"
            + "#subdirectory=packages/naip-cost\n",
        ),
        (
            "    'naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + "',\n",
            "naip-llm",
            "naip-llm-v0.2.2",
            "    'naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.2", pkg="naip-llm") + "',\n",
        ),
        (
            "naip-llm @ git+https://github.com/bnairn/naip-platform.git@naip-llm-v0.2.1\n",
            "naip-llm",
            "naip-llm-v0.2.2",
            "naip-llm @ git+https://github.com/bnairn/naip-platform.git@naip-llm-v0.2.2\n",
        ),
        (
            "naip-cost @ git+ssh://git@github.com/bnairn/naip-platform.git@naip-cost-v0.1.0"
            + "#subdirectory=packages/naip-cost\n",
            "naip-cost",
            "naip-cost-v0.2.0",
            "naip-cost @ git+ssh://git@github.com/bnairn/naip-platform.git@naip-cost-v0.2.0"
            + "#subdirectory=packages/naip-cost\n",
        ),
        (
            "naip-evals @ https://github.com/bnairn/naip-platform.git@naip-evals-v0.1.0"
            + "#subdirectory=packages/naip-evals\n",
            "naip-evals",
            "naip-evals-v0.1.1",
            "naip-evals @ https://github.com/bnairn/naip-platform.git@naip-evals-v0.1.1"
            + "#subdirectory=packages/naip-evals\n",
        ),
        (
            '    "naip-llm[openai] @ ' + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + '",  # pin\n',
            "naip-llm",
            "naip-llm-v0.2.2",
            '    "naip-llm[openai] @ ' + GIT_PIN.format(tag="naip-llm-v0.2.2", pkg="naip-llm") + '",  # pin\n',
        ),
        (
            "naip-llm  @ " + ARCHIVE.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + "\n",
            "naip-llm",
            "naip-llm-v0.2.2",
            "naip-llm  @ " + ARCHIVE.format(tag="naip-llm-v0.2.2", pkg="naip-llm") + "\n",
        ),
        (
            "naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + ' ; python_version >= "3.11"\n',
            "naip-llm",
            "naip-llm-v0.2.2",
            "naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.2", pkg="naip-llm") + ' ; python_version >= "3.11"\n',
        ),
        (
            "naip-llm @ git+https://github.com/bnairn/naip-platform.git@naip-llm-v0.2.1"
            + "#egg=naip-llm&subdirectory=packages/naip-llm\n",
            "naip-llm",
            "naip-llm-v0.2.2",
            "naip-llm @ git+https://github.com/bnairn/naip-platform.git@naip-llm-v0.2.2"
            + "#egg=naip-llm&subdirectory=packages/naip-llm\n",
        ),
        (
            "naip-llm @ " + ARCHIVE.format(tag="naip-llm-v0.2.1", pkg="custom/naip-llm") + "\n",
            "naip-llm",
            "naip-llm-v0.2.2",
            "naip-llm @ " + ARCHIVE.format(tag="naip-llm-v0.2.2", pkg="custom/naip-llm") + "\n",
        ),
        (
            'naip-llm = { git = "https://github.com/bnairn/naip-platform.git", '
            + 'tag = "naip-llm-v0.2.1", subdirectory = "packages/naip-llm" }\n',
            "naip-llm",
            "naip-llm-v0.2.2",
            'naip-llm = { git = "https://github.com/bnairn/naip-platform.git", '
            + 'tag = "naip-llm-v0.2.2", subdirectory = "packages/naip-llm" }\n',
        ),
        (
            "naip-obs = { git = 'https://github.com/bnairn/naip-platform.git', "
            + "rev = 'naip-obs-v0.4.0', subdirectory = 'pkg/naip-obs' }\n",
            "naip-obs",
            "naip-obs-v0.5.0",
            "naip-obs = { git = 'https://github.com/bnairn/naip-platform.git', "
            + "rev = 'naip-obs-v0.5.0', subdirectory = 'pkg/naip-obs' }\n",
        ),
    ],
)
def test_bump_pin_formats(before: str, package: str, tag: str, after: str) -> None:
    updated, changed = rel.bump_pin(before, package, tag)
    assert changed is True
    assert updated == after
    assert rel.current_pin_tags(updated, package) == [tag]


def test_already_current_pin_is_unchanged() -> None:
    content = (
        '    "naip-llm @ '
        + ARCHIVE.format(tag="naip-llm-v0.2.2", pkg="naip-llm")
        + '",\n'
        "naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.2", pkg="naip-llm") + "\n"
    )
    updated, changed = rel.bump_pin(content, "naip-llm", "naip-llm-v0.2.2")
    assert changed is False
    assert updated == content


def test_unrelated_requirements_are_left_alone() -> None:
    content = (
        'dependencies = [\n'
        '    "naip-obs>=0.4.0",\n'
        '    "naip-llm @ https://example.com/naip-llm-v0.1.0.tar.gz",\n'
        '    "other @ git+https://github.com/other/naip-platform.git@naip-llm-v0.1.0",\n'
        ']\n'
    )
    updated, changed = rel.bump_pin(content, "naip-llm", "naip-llm-v0.2.2")
    assert changed is False
    assert updated == content
    assert rel.current_pin_tags(content, "naip-llm") == []


def test_bumping_one_package_leaves_the_others() -> None:
    content = (
        '    "naip-obs @ ' + ARCHIVE.format(tag="naip-obs-v0.4.0", pkg="naip-obs") + '",\n'
        '    "naip-llm @ ' + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + '",\n'
    )
    updated, changed = rel.bump_pin(content, "naip-llm", "naip-llm-v0.2.2")
    assert changed is True
    assert "naip-obs-v0.4.0" in updated
    assert "naip-llm-v0.2.1" not in updated
    assert "subdirectory=packages/naip-llm" in updated
    assert "subdirectory=packages/naip-obs" in updated


def test_multiple_packages_bumped_in_one_change() -> None:
    """One consumer PR can carry every package cut in the same release."""
    content = "\n".join([
        "[project]",
        "dependencies = [",
        '    "naip-obs @ ' + ARCHIVE.format(tag="naip-obs-v0.4.0", pkg="naip-obs") + '",',
        '    "naip-cost @ ' + ARCHIVE.format(tag="naip-cost-v0.2.0", pkg="naip-cost") + '",',
        '    "naip-llm[openai] @ ' + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + '",',
        "]",
        "[dependency-groups]",
        "dev = [",
        '    "naip-evals @ ' + ARCHIVE.format(tag="naip-evals-v0.1.0", pkg="naip-evals") + '",',
        "]",
        "",
    ])
    releases = [
        rel.release_for("naip-llm", "0.2.2"),
        rel.release_for("naip-obs", "0.5.0"),
        rel.release_for("naip-evals", "0.1.1"),
    ]
    updated, changed = rel.bump_releases(content, releases)
    assert changed is True
    assert "naip-obs-v0.5.0" in updated
    assert "naip-llm-v0.2.2" in updated
    assert "naip-llm[openai]" in updated
    assert "naip-evals-v0.1.1" in updated
    assert "naip-cost-v0.2.0" in updated
    assert "naip-obs-v0.4.0" not in updated
    assert "subdirectory=packages/naip-llm" in updated
    selected, skipped = rel.applicable_releases(content, releases)
    assert [item.package for item in selected] == ["naip-llm", "naip-obs", "naip-evals"]
    assert skipped == []
    again, changed_again = rel.bump_releases(updated, releases)
    assert changed_again is False
    assert again == updated


def test_table_tag_wins_over_rev() -> None:
    content = (
        'naip-llm = { git = "https://github.com/bnairn/naip-platform.git", '
        'tag = "naip-llm-v0.2.1", rev = "naip-llm-v0.2.1", subdirectory = "packages/naip-llm" }\n'
    )
    updated, changed = rel.bump_pin(content, "naip-llm", "naip-llm-v0.2.2")
    assert changed is True
    assert 'tag = "naip-llm-v0.2.2"' in updated
    assert 'rev = "naip-llm-v0.2.1"' in updated
    assert 'subdirectory = "packages/naip-llm"' in updated


def test_bump_pin_rejects_a_bad_tag() -> None:
    with pytest.raises(ValueError):
        rel.bump_pin("naip-llm @ " + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm"), "naip-llm", "naip-llm v0.2.2")


CHANGELOG = """# Changelog

## Unreleased
- Not released yet.

## 0.2.2 (2026-12-13)
- Keep cache_control blocks.
- Still part of 0.2.2.

### Detail
Nested heading stays in the section.

## 0.2.20 (2026-12-13)
- A different version.

## 0.2.1 (2026-12-11)
- Optional max_tokens.

## 0.1.0 (2026-12-11)
- First release.
"""


def test_extract_changelog_section_stops_at_the_next_version() -> None:
    notes = rel.extract_changelog(CHANGELOG, "0.2.2", "naip-llm")
    assert notes.startswith("## 0.2.2 (2026-12-13)\n")
    assert "cache_control" in notes
    assert "### Detail" in notes
    assert "Nested heading" in notes
    assert "0.2.1" not in notes
    assert "0.2.20" not in notes
    assert "Unreleased" not in notes
    assert notes.endswith("\n")


def test_extract_changelog_last_section_and_exact_version() -> None:
    last = rel.extract_changelog(CHANGELOG, "0.1.0", "naip-llm")
    assert "First release." in last
    assert "0.2.1" not in last
    missing = rel.extract_changelog(CHANGELOG, "0.2", "naip-llm")
    assert missing == "No changelog entry for naip-llm 0.2.\n"
    prefix = rel.extract_changelog(CHANGELOG, "0.2.20", "naip-llm")
    assert prefix.startswith("## 0.2.20 ")
    assert "cache_control" not in prefix


def test_extract_bracketed_heading_and_missing_file(tmp_path: Path) -> None:
    text = "## [0.3.0] - 2026-12-13\n- Bracketed.\n"
    assert rel.extract_changelog(text, "0.3.0", "naip-obs") == "## [0.3.0] - 2026-12-13\n- Bracketed.\n"
    notes = rel.changelog_notes(tmp_path, rel.release_for("naip-cost", "0.2.0", "packages/naip-cost"))
    assert notes == "No changelog entry for naip-cost 0.2.0.\n"


def test_discover_packages_reads_name_and_version(tmp_path: Path) -> None:
    write_package(tmp_path, "naip-beta", "0.1.0")
    write_package(tmp_path, "naip-alpha", "1.2.3")
    (tmp_path / "packages" / "other").mkdir()
    (tmp_path / "packages" / "other" / "pyproject.toml").write_text(
        '[project]\nname = "other"\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    found = rel.discover_packages(tmp_path)
    assert [(item.name, item.version, item.path) for item in found] == [
        ("naip-alpha", "1.2.3", "packages/naip-alpha"),
        ("naip-beta", "0.1.0", "packages/naip-beta"),
    ]


def test_workspace_packages_are_discovered() -> None:
    names = {item.name for item in rel.discover_packages(ROOT)}
    assert {"naip-obs", "naip-cost", "naip-llm", "naip-evals"} <= names


def test_untagged_releases_skip_existing_tags(tmp_path: Path) -> None:
    write_package(tmp_path, "naip-obs", "0.5.0")
    write_package(tmp_path, "naip-llm", "0.2.2")
    packages = rel.discover_packages(tmp_path)
    pending = rel.untagged_releases(packages, {"naip-obs-v0.5.0"})
    assert [item.tag for item in pending] == ["naip-llm-v0.2.2"]
    assert rel.untagged_releases(packages, {"naip-obs-v0.5.0", "naip-llm-v0.2.2"}) == []


def test_detect_releases_cli_writes_json_and_github_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    write_package(tmp_path, "naip-llm", "0.2.3")
    write_package(tmp_path, "naip-obs", "0.5.0")
    init_repo(tmp_path)
    commit_all(tmp_path)
    bare = tmp_path.parent / f"origin-{tmp_path.name}.git"
    init_bare(bare)
    git(tmp_path, "remote", "add", "origin", str(bare))
    git(tmp_path, "push", "-u", "origin", "HEAD")
    git(tmp_path, "tag", "naip-obs-v0.5.0")
    git(tmp_path, "push", "origin", "refs/tags/naip-obs-v0.5.0")
    output = tmp_path.parent / f"github-output-{tmp_path.name}.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert rel.main(["detect-releases", "--root", str(tmp_path)]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload == [{
        "package": "naip-llm",
        "version": "0.2.3",
        "tag": "naip-llm-v0.2.3",
        "path": "packages/naip-llm",
    }]
    assert "untagged 1: naip-llm 0.2.3" in captured.err
    text = output.read_text(encoding="utf-8")
    assert "has_releases=true\n" in text
    assert "count=1\n" in text
    assert "naip-llm-v0.2.3" in text
    assert text.strip().endswith("NAIP_RELEASE_JSON")


def test_remote_tag_suppresses_a_release(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    write_package(repo, "naip-obs", "0.5.0")
    commit_all(repo)
    bare = tmp_path / "origin.git"
    init_bare(bare)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "HEAD")
    git(repo, "tag", "naip-obs-v0.5.0")
    git(repo, "push", "origin", "refs/tags/naip-obs-v0.5.0")
    git(repo, "tag", "-d", "naip-obs-v0.5.0")
    assert "naip-obs-v0.5.0" not in rel.local_tags(repo)
    assert rel.detect_releases(repo) == []


def _fake_gh(directory: Path) -> None:
    script = directory / "gh"
    script.write_text(
        """#!/usr/bin/env python3
import os, sys
from pathlib import Path
log = Path(os.environ["FAKE_GH_LOG"])
state = Path(os.environ["FAKE_GH_RELEASES"])
args = sys.argv[1:]
with log.open("a", encoding="utf-8") as handle:
    handle.write(" ".join(args) + "\\n")
    if "--notes-file" in args:
        notes = Path(args[args.index("--notes-file") + 1]).read_text(encoding="utf-8")
        handle.write("NOTES<<\\n" + notes + "NOTES\\n")
if args[:2] == ["release", "view"]:
    have = set(state.read_text(encoding="utf-8").split()) if state.exists() else set()
    sys.exit(0 if args[2] in have else 1)
if args[:2] == ["release", "create"]:
    if "--verify-tag" not in args or "--target" not in args:
        print("missing --verify-tag or --target", file=sys.stderr)
        sys.exit(2)
    tag = args[2]
    have = set(state.read_text(encoding="utf-8").split()) if state.exists() else set()
    if tag in have:
        print("release exists", file=sys.stderr)
        sys.exit(1)
    have.add(tag)
    state.write_text("\\n".join(sorted(have)), encoding="utf-8")
    sys.exit(0)
print(f"unexpected: {args}", file=sys.stderr)
sys.exit(2)
""",
        encoding="utf-8",
    )
    script.chmod(0o755)


def test_cut_releases_is_idempotent_and_lightweight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    write_package(
        repo,
        "naip-obs",
        "0.5.0",
        "# Changelog\n\n## 0.5.0 (2026-12-11)\n- Route templates on http events.\n",
    )
    sha = commit_all(repo)
    bare = tmp_path / "origin.git"
    init_bare(bare)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "HEAD")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _fake_gh(bin_dir)
    log = tmp_path / "gh.log"
    state = tmp_path / "releases.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_GH_LOG", str(log))
    monkeypatch.setenv("FAKE_GH_RELEASES", str(state))
    monkeypatch.setenv("GH_TOKEN", "test-token")
    release = rel.release_for("naip-obs", "0.5.0", "packages/naip-obs")

    planned = rel.cut_releases(repo, [release], dry_run=True)
    assert planned == ["naip-obs-v0.5.0"]
    assert rel.local_tags(repo) == set()
    assert not log.exists()

    created = rel.cut_releases(repo, [release])
    assert created == ["naip-obs-v0.5.0"]
    kind = git(bare, "cat-file", "-t", "naip-obs-v0.5.0").stdout.strip()
    assert kind == "commit"
    assert git(bare, "rev-parse", "naip-obs-v0.5.0^{}").stdout.strip() == sha
    recorded = log.read_text(encoding="utf-8")
    assert "release create naip-obs-v0.5.0" in recorded
    assert "--verify-tag" in recorded
    assert sha in recorded
    assert "Route templates on http events." in recorded

    again = rel.cut_releases(repo, [release])
    assert again == []
    assert recorded.count("release create") == log.read_text(encoding="utf-8").count("release create")
    assert rel.detect_releases(repo) == []

    # Tag exists, GitHub Release was lost: publish the release again and do not move the tag.
    state.write_text("", encoding="utf-8")
    healed = rel.cut_releases(repo, [release])
    assert healed == ["naip-obs-v0.5.0"]
    assert git(bare, "cat-file", "-t", "naip-obs-v0.5.0").stdout.strip() == "commit"
    assert git(bare, "rev-parse", "naip-obs-v0.5.0^{}").stdout.strip() == sha


def test_cut_releases_refuses_to_move_an_existing_tag(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    init_repo(repo)
    write_package(repo, "naip-llm", "0.2.2")
    commit_all(repo, "first")
    git(repo, "tag", "naip-llm-v0.2.2")
    write_package(repo, "naip-cost", "0.2.0")
    (repo / "packages" / "naip-llm" / "pyproject.toml").write_text(
        '[project]\nname = "naip-llm"\nversion = "0.2.2"\n',
        encoding="utf-8",
    )
    commit_all(repo, "second")
    bare = tmp_path / "origin.git"
    init_bare(bare)
    git(repo, "remote", "add", "origin", str(bare))
    git(repo, "push", "-u", "origin", "HEAD")
    with pytest.raises(RuntimeError, match="refusing to move"):
        rel.cut_releases(repo, [rel.release_for("naip-llm", "0.2.2")])


def test_consumer_manifest_lists_downstream_apps() -> None:
    consumers = rel.load_consumers(ROOT / "releases" / "consumers.json")
    assert [(item.repo, item.pyproject, item.base) for item in consumers] == [
        ("bnairn/companion", "api/pyproject.toml", "main"),
        ("bnairn/workgraph", "pyproject.toml", "main"),
        ("bnairn/chief-of-staff", "pyproject.toml", "main"),
        ("bnairn/n886b-digital-twin", "pyproject.toml", "main"),
        ("bnairn/swon", "pyproject.toml", "main"),
    ]


def test_filter_consumers_rejects_unknown_repos(tmp_path: Path) -> None:
    path = tmp_path / "consumers.json"
    path.write_text(
        json.dumps({"consumers": [
            {"repo": "bnairn/companion", "pyproject": "api/pyproject.toml"},
            {"repo": "../evil", "pyproject": "pyproject.toml"},
        ]}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid repo"):
        rel.load_consumers(path)
    consumers = rel.load_consumers(ROOT / "releases" / "consumers.json")
    selected = rel.filter_consumers(consumers, ["bnairn/workgraph"])
    assert [item.repo for item in selected] == ["bnairn/workgraph"]
    with pytest.raises(ValueError, match="unknown consumer"):
        rel.filter_consumers(consumers, ["bnairn/not-a-consumer"])


def test_branch_name_commit_message_and_pr_body() -> None:
    one = [rel.release_for("naip-llm", "0.2.2")]
    assert rel.branch_name(one) == "chore/bump-naip-llm-0.2.2"
    assert rel.commit_message(one).splitlines()[0] == "chore: bump naip-llm to 0.2.2"
    two = [rel.release_for("naip-llm", "0.2.3"), rel.release_for("naip-obs", "0.6.0")]
    assert rel.branch_name(two) == "chore/bump-naip-llm-0.2.3+naip-obs-0.6.0"
    body = rel.render_pr_body(two, {
        "naip-llm": "No changelog entry for naip-llm 0.2.3.\n",
        "naip-obs": "## 0.6.0 (2026-12-13)\n- Events.\n",
    })
    assert "https://github.com/bnairn/naip-platform/releases/tag/naip-llm-v0.2.3" in body
    assert "https://github.com/bnairn/naip-platform/releases/tag/naip-obs-v0.6.0" in body
    assert "No changelog entry for naip-llm 0.2.3." in body
    assert "## 0.6.0 (2026-12-13)" in body
    assert body.index("naip-llm") < body.index("naip-obs") or "naip-obs" in body.split("naip-llm")[0]


def test_release_from_tag_rejects_a_mismatch() -> None:
    release = rel.release_from_tag("naip-llm", "naip-llm-v0.2.2", version="0.2.2")
    assert release.version == "0.2.2"
    with pytest.raises(ValueError):
        rel.release_from_tag("naip-obs", "naip-llm-v0.2.2")
    with pytest.raises(ValueError):
        rel.release_from_tag("naip-llm", "naip-llm-v0.2.2", version="0.2.3")


def test_bump_pin_cli_inplace(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(
        '"naip-llm @ ' + GIT_PIN.format(tag="naip-llm-v0.2.1", pkg="naip-llm") + '"\n',
        encoding="utf-8",
    )
    assert rel.main(["bump-pin", "--package", "naip-llm", "--tag", "naip-llm-v0.2.2", "--file", str(path), "--inplace"]) == 0
    assert capsys.readouterr().out.strip() == "changed=true"
    assert "naip-llm-v0.2.2" in path.read_text(encoding="utf-8")
    assert rel.main(["bump-pin", "--package", "naip-llm", "--tag", "naip-llm-v0.2.2", "--file", str(path), "--inplace"]) == 0
    assert capsys.readouterr().out.strip() == "changed=false"


def test_askpass_prints_the_installation_token(tmp_path: Path) -> None:
    path = rel.write_askpass(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert "NAIP_APP_TOKEN" in text
    assert "NAIP_RELEASE_PAT" not in text
    assert path.stat().st_mode & 0o777 == 0o700
    env = os.environ.copy()
    env["NAIP_APP_TOKEN"] = "fake-key"
    user = subprocess.run(
        [str(path), "Username for 'https://github.com':"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert user.stdout == "x-access-token\n"
    password = subprocess.run([str(path), "Password:"], check=True, capture_output=True, text=True, env=env)
    assert password.stdout == "fake-key\n"


def test_propagate_env_replaces_the_job_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "job-token")
    monkeypatch.setenv("GH_TOKEN", "job-token")
    monkeypatch.setenv("NAIP_RELEASE_PAT", "fake-key")
    env = rel.propagate_env("app-token", rel.write_askpass(tmp_path))
    assert env["NAIP_APP_TOKEN"] == "app-token"
    assert env["GH_TOKEN"] == "app-token"
    assert env["GITHUB_TOKEN"] == "app-token"
    assert "NAIP_RELEASE_PAT" not in env
    assert env["GIT_ASKPASS"].endswith("git-askpass.sh")
    assert env["GIT_TERMINAL_PROMPT"] == "0"


def test_propagate_rejects_a_blank_token(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="NAIP_APP_TOKEN is empty"):
        rel.propagate(
            tmp_path,
            [],
            consumers_path=tmp_path / "consumers.json",
            repos=None,
            dry_run=True,
            token=" \n",
        )


def test_propagate_cli_reads_the_installation_token(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("NAIP_APP_TOKEN", raising=False)
    monkeypatch.delenv("REPOS", raising=False)
    monkeypatch.delenv("PACKAGE", raising=False)
    monkeypatch.delenv("TAG", raising=False)
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.setenv("NAIP_RELEASE_PAT", "fake-key")
    monkeypatch.setenv("RELEASES_JSON", "[]")
    assert rel.main(["propagate", "--root", str(ROOT)]) == 1
    assert "NAIP_APP_TOKEN is empty" in capsys.readouterr().err

    monkeypatch.setenv("NAIP_APP_TOKEN", "fake-key")
    assert rel.main(["propagate", "--root", str(ROOT)]) == 0
    assert capsys.readouterr().out.strip() == "no releases to propagate"


def test_extract_changelog_cli_falls_back_for_a_missing_section(capsys: pytest.CaptureFixture[str]) -> None:
    code = rel.main(["extract-changelog", "naip-llm", "--version", "9.9.9", "--root", str(ROOT)])
    assert code == 0
    assert capsys.readouterr().out == "No changelog entry for naip-llm 9.9.9.\n"


# ---- pins for naip packages a release newly depends on -------------------------------------------

META = {
    "naip-config": ("0.1.0", []),
    "naip-obs": ("0.6.0", ["naip-config"]),
    "naip-cost": ("0.2.0", []),
    "naip-llm": ("0.3.0", ["naip-obs", "naip-cost"]),
}
TAGS = {"naip-config-v0.1.0", "naip-obs-v0.6.0", "naip-cost-v0.2.0", "naip-llm-v0.3.0"}


def consumer_pyproject(*pins: tuple[str, str], fmt: str = ARCHIVE) -> str:
    lines = "".join(f'    "{pkg} @ {fmt.format(tag=tag, pkg=pkg)}",\n' for pkg, tag in pins)
    return f'[project]\nname = "app"\nversion = "1.0.0"\ndependencies = [\n    "httpx>=0.27",\n{lines}]\n'


def test_workspace_dependencies_are_read_from_pyproject() -> None:
    meta = rel.naip_dependencies(ROOT)
    assert set(meta["naip-llm"][1]) >= {"naip-obs", "naip-cost"}
    assert meta["naip-cost"][1] == []


def test_required_naip_is_transitive() -> None:
    assert rel.required_naip(["naip-llm"], META) == ["naip-config", "naip-cost", "naip-obs"]
    assert rel.required_naip(["naip-cost"], META) == []


def test_a_new_dependency_gets_a_pin_in_the_same_format() -> None:
    content = consumer_pyproject(("naip-obs", "naip-obs-v0.6.0"))
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    updated, added = rel.add_missing_pins(content, [release], META, TAGS)
    assert [r.tag for r in added] == ["naip-config-v0.1.0"]
    expected = '    "naip-config @ ' + ARCHIVE.format(tag="naip-config-v0.1.0", pkg="naip-config") + '",\n'
    assert expected in updated
    deps = rel.tomllib_loads(updated)["project"]["dependencies"]
    assert any(d.startswith("naip-config @ ") for d in deps) and len(deps) == 3


def test_git_pins_are_copied_as_git_pins() -> None:
    content = consumer_pyproject(("naip-obs", "naip-obs-v0.6.0"), fmt=GIT_PIN)
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    updated, _ = rel.add_missing_pins(content, [release], META, TAGS)
    assert GIT_PIN.format(tag="naip-config-v0.1.0", pkg="naip-config") in updated


def test_existing_pins_are_left_alone() -> None:
    content = consumer_pyproject(("naip-config", "naip-config-v0.1.0"), ("naip-obs", "naip-obs-v0.6.0"))
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    assert rel.add_missing_pins(content, [release], META, TAGS) == (content, [])


def test_the_last_item_without_a_trailing_comma_still_parses() -> None:
    content = consumer_pyproject(("naip-obs", "naip-obs-v0.6.0")).replace('",\n]', '"\n]')
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    updated, added = rel.add_missing_pins(content, [release], META, TAGS)
    assert added and len(rel.tomllib_loads(updated)["project"]["dependencies"]) == 3


def test_an_untagged_dependency_fails_instead_of_pinning_a_missing_tag() -> None:
    content = consumer_pyproject(("naip-obs", "naip-obs-v0.6.0"))
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    with pytest.raises(RuntimeError, match="no tag naip-config-v0.1.0"):
        rel.add_missing_pins(content, [release], META, TAGS - {"naip-config-v0.1.0"})


def test_a_single_line_array_is_left_for_a_human() -> None:
    url = ARCHIVE.format(tag="naip-obs-v0.6.0", pkg="naip-obs")
    content = f'[project]\nname = "app"\nversion = "1"\ndependencies = ["httpx", "naip-obs @ {url}"]\n'
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    with pytest.raises(RuntimeError, match="by hand"):
        rel.add_missing_pins(content, [release], META, TAGS)


def test_upsert_pr_names_the_branch_explicitly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # gh no longer infers the head branch from the checkout (the push is HEAD:refs/heads/<branch>).
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 1, "", "no pull requests found for branch")
        return subprocess.CompletedProcess(cmd, 0, "https://github.com/o/app/pull/1\n", "")

    monkeypatch.setattr(rel, "run", fake_run)
    (tmp_path / ".git").mkdir()
    rels = [rel.Release("naip-obs", "0.6.0", "naip-obs-v0.6.0")]
    consumer = rel.Consumer(repo="o/app", pyproject="pyproject.toml")
    rel.upsert_pr(tmp_path, consumer, rels, {}, {})
    branch = rel.branch_name(rels)
    view, create = calls
    assert view[:4] == ["gh", "pr", "view", branch]
    assert create[create.index("--head") + 1] == branch


# ---- PyPI version ranges (NP-0017, naip-platform#50) ----------------------------------------------


def pypi_pyproject(*reqs: str) -> str:
    lines = "".join(f'    "{req}",\n' for req in reqs)
    return f'[project]\nname = "app"\nversion = "1.0.0"\ndependencies = [\n    "httpx>=0.27",\n{lines}]\n'


@pytest.mark.parametrize(
    ("version", "expected"),
    [("0.6.0", ">=0.6.0,<0.7"), ("0.6.2", ">=0.6.2,<0.7"), ("0.10.1", ">=0.10.1,<0.11"), ("1.2.3", ">=1.2.3,<2")],
)
def test_version_range_stops_before_the_next_breaking_version(version: str, expected: str) -> None:
    assert rel.version_range(version) == expected


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('"naip-obs>=0.6.0,<0.7"', '"naip-obs>=0.7.0,<0.8"'),
        ('"naip-obs>=0.6,<0.7"', '"naip-obs>=0.7.0,<0.8"'),
        ('"naip-obs >= 0.6.0, < 0.7"', '"naip-obs >=0.7.0,<0.8"'),
        ('"naip-obs[cost]>=0.6.0,<0.7"', '"naip-obs[cost]>=0.7.0,<0.8"'),
        ("'naip-obs~=0.6.0'", "'naip-obs>=0.7.0,<0.8'"),
        ('"naip-obs>=0.6.0,<0.7; python_version >= \'3.12\'"', '"naip-obs>=0.7.0,<0.8; python_version >= \'3.12\'"'),
        ('dev = ["pytest>=8", "naip-obs==0.6.0"]', 'dev = ["pytest>=8", "naip-obs>=0.7.0,<0.8"]'),
    ],
)
def test_bump_pin_rewrites_a_pypi_range(before: str, after: str) -> None:
    updated, changed = rel.bump_pin(before + "\n", "naip-obs", "naip-obs-v0.7.0")
    assert (updated, changed) == (after + "\n", True)


def test_pypi_range_leaves_lookalikes_alone() -> None:
    content = (
        '# "naip-obs>=0.5" was the old pin\n'
        '    "naip-obs-extra>=0.6.0,<0.7",\n'
        '    "naip-obs",\n'
        '    "naip-obs>=0.7.0,<0.8",\n'
    )
    assert rel.bump_pin(content, "naip-obs", "naip-obs-v0.7.0") == (content, False)


def test_applicable_releases_reads_pypi_ranges() -> None:
    content = pypi_pyproject("naip-obs>=0.6.0,<0.7", "naip-llm>=0.3.0,<0.4")
    releases = [
        rel.release_for("naip-obs", "0.6.1"),
        rel.release_for("naip-llm", "0.3.0"),
        rel.release_for("naip-cost", "0.3.0"),
    ]
    selected, skipped = rel.applicable_releases(content, releases)
    assert [r.package for r in selected] == ["naip-obs"]
    assert skipped == ["naip-llm already at naip-llm-v0.3.0", "does not pin naip-cost"]
    updated, changed = rel.bump_releases(content, selected)
    assert changed and '"naip-obs>=0.6.1,<0.7"' in updated and '"naip-llm>=0.3.0,<0.4"' in updated


def test_pypi_consumers_get_no_extra_pins() -> None:
    # PyPI resolves naip-obs's dependency on naip-config; the app doesn't list it.
    content = pypi_pyproject("naip-obs>=0.6.0,<0.7")
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    assert rel.add_missing_pins(content, [release], META, TAGS) == (content, [])


def test_a_url_consumer_with_a_range_pinned_dependency_needs_no_new_pin() -> None:
    content = consumer_pyproject(("naip-obs", "naip-obs-v0.6.0")).replace(
        '    "httpx>=0.27",\n', '    "httpx>=0.27",\n    "naip-config>=0.1.0,<0.2",\n'
    )
    release = rel.release_for("naip-obs", "0.6.0", "packages/naip-obs")
    assert rel.add_missing_pins(content, [release], META, TAGS) == (content, [])
