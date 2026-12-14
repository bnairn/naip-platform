"""scripts/verify.py: release metadata (versions, changelogs, uv.lock, consumers) must agree."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

import scripts.verify as ver

ROOT = Path(__file__).resolve().parents[1]

CONSUMERS = {
    "consumers": [
        {"repo": "bnairn/companion", "pyproject": "api/pyproject.toml", "base": "main"},
        {"repo": "bnairn/workgraph", "pyproject": "pyproject.toml"},
    ]
}


def write_package(root: Path, name: str, version: str, changelog: str | None) -> None:
    directory = root / "packages" / name
    directory.mkdir(parents=True)
    (directory / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "{version}"\n', encoding="utf-8")
    if changelog is not None:
        (directory / "CHANGELOG.md").write_text(changelog, encoding="utf-8")


def write_lock(root: Path, members: dict[str, str]) -> None:
    blocks = ['version = 1\nrevision = 5\nrequires-python = ">=3.11"\n']
    blocks.append('[[package]]\nname = "anyio"\nversion = "4.16.0"\nsource = { registry = "https://pypi.org/simple" }\n')
    for name, version in members.items():
        blocks.append(f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ editable = "packages/{name}" }}\n')
    blocks.append('[[package]]\nname = "naip-platform"\nversion = "0.0.0"\nsource = { virtual = "." }\n')
    (root / "uv.lock").write_text("\n".join(blocks), encoding="utf-8")


def write_consumers(root: Path, data: object) -> None:
    (root / "releases").mkdir(exist_ok=True)
    (root / "releases" / "consumers.json").write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write_package(tmp_path, "naip-llm", "0.2.2", "# naip-llm\n\n## Unreleased\n\n- x\n\n## 0.2.2 (2026-12-13)\n\n- y\n")
    write_package(tmp_path, "naip-obs", "0.5.0", "# naip-obs\n\n## [0.5.0] - 2026-12-11\n\n- z\n")
    write_lock(tmp_path, {"naip-llm": "0.2.2", "naip-obs": "0.5.0"})
    write_consumers(tmp_path, CONSUMERS)
    return tmp_path


def test_this_repository_passes() -> None:
    assert ver.verify(ROOT) == []


def test_consistent_metadata_passes(repo: Path) -> None:
    assert ver.verify(repo) == []


def test_version_without_changelog_heading(repo: Path) -> None:
    (repo / "packages" / "naip-obs" / "pyproject.toml").write_text(
        '[project]\nname = "naip-obs"\nversion = "0.6.0"\n', encoding="utf-8"
    )
    write_lock(repo, {"naip-llm": "0.2.2", "naip-obs": "0.6.0"})
    assert ver.verify(repo) == [
        "packages/naip-obs/CHANGELOG.md: no '## 0.6.0' heading for naip-obs 0.6.0",
    ]


def test_version_mentioned_only_in_a_bullet_is_not_a_heading(repo: Path) -> None:
    path = repo / "packages" / "naip-llm" / "CHANGELOG.md"
    path.write_text("# naip-llm\n\n## Unreleased\n\n- prepare 0.2.2\n", encoding="utf-8")
    assert ver.verify(repo) == ["packages/naip-llm/CHANGELOG.md: no '## 0.2.2' heading for naip-llm 0.2.2"]


def test_missing_changelog(repo: Path) -> None:
    (repo / "packages" / "naip-llm" / "CHANGELOG.md").unlink()
    assert ver.verify(repo) == ["packages/naip-llm: no CHANGELOG.md"]


def test_lock_version_disagrees_with_pyproject(repo: Path) -> None:
    write_lock(repo, {"naip-llm": "0.2.1", "naip-obs": "0.5.0"})
    assert ver.verify(repo) == [
        "uv.lock: naip-llm is 0.2.1, but packages/naip-llm/pyproject.toml says 0.2.2 (run `uv lock`)",
    ]


def test_lock_missing_a_member(repo: Path) -> None:
    write_lock(repo, {"naip-llm": "0.2.2"})
    assert ver.verify(repo) == ["uv.lock: workspace member naip-obs is missing (run `uv lock`)"]


def test_lock_lists_a_removed_member(repo: Path) -> None:
    write_lock(repo, {"naip-llm": "0.2.2", "naip-obs": "0.5.0", "naip-old": "0.1.0"})
    assert ver.verify(repo) == [
        "uv.lock: lists workspace member naip-old, which is not under packages/ (run `uv lock`)",
    ]


def test_lock_missing_or_unparseable(repo: Path) -> None:
    (repo / "uv.lock").write_text("not = [toml", encoding="utf-8")
    problems = ver.verify(repo)
    assert len(problems) == 1 and problems[0].startswith("uv.lock: invalid TOML")
    (repo / "uv.lock").unlink()
    assert ver.verify(repo) == ["uv.lock is missing"]


def test_consumer_listed_twice(repo: Path) -> None:
    data = {"consumers": [*CONSUMERS["consumers"], {"repo": "bnairn/workgraph", "pyproject": "pyproject.toml"}]}
    write_consumers(repo, data)
    assert ver.verify(repo) == ["releases/consumers.json: bnairn/workgraph is listed twice"]


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"consumers": []}, "has no consumers"),
        ({"consumers": [{"pyproject": "pyproject.toml"}]}, "missing key 'repo'"),
        ({"consumers": [{"repo": "companion", "pyproject": "pyproject.toml"}]}, "invalid repo"),
        ({"consumers": [{"repo": "bnairn/x", "pyproject": "../pyproject.toml"}]}, "invalid pyproject path"),
        ({"consumers": [{"repo": "bnairn/x", "pyproject": "pyproject.toml", "base": "a b"}]}, "invalid branch"),
        ({"consumers": ["bnairn/x"]}, "must be an object"),
        ([], "releases/consumers.json: "),
    ],
)
def test_malformed_consumer_entry(repo: Path, data: object, expected: str) -> None:
    write_consumers(repo, data)
    problems = ver.verify(repo)
    assert len(problems) == 1
    assert problems[0].startswith("releases/consumers.json: ")
    assert expected in problems[0]


def test_consumers_invalid_json_or_missing(repo: Path) -> None:
    (repo / "releases" / "consumers.json").write_text("{", encoding="utf-8")
    problems = ver.verify(repo)
    assert len(problems) == 1 and problems[0].startswith("releases/consumers.json: invalid JSON")
    (repo / "releases" / "consumers.json").unlink()
    assert ver.verify(repo) == ["releases/consumers.json is missing"]


def test_package_without_version(repo: Path) -> None:
    (repo / "packages" / "naip-obs" / "pyproject.toml").write_text('[project]\nname = "naip-obs"\n', encoding="utf-8")
    problems = ver.verify(repo)
    assert len(problems) == 1 and "missing project.name or project.version" in problems[0]


def test_problems_are_all_reported_together(repo: Path) -> None:
    (repo / "packages" / "naip-llm" / "CHANGELOG.md").unlink()
    write_lock(repo, {"naip-llm": "0.2.1", "naip-obs": "0.5.0"})
    write_consumers(repo, {"consumers": [CONSUMERS["consumers"][0], CONSUMERS["consumers"][0]]})
    assert len(ver.verify(repo)) == 3


def test_cli_runs_as_a_plain_script_and_exits_1_on_problems(repo: Path) -> None:
    script = ROOT / "scripts" / "verify.py"
    ok = subprocess.run([sys.executable, str(script), "--root", str(ROOT)], check=False, capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert "release metadata ok" in ok.stdout
    write_lock(repo, {"naip-llm": "0.2.1", "naip-obs": "0.5.0"})
    bad = subprocess.run([sys.executable, str(script), "--root", str(repo)], check=False, capture_output=True, text=True)
    assert bad.returncode == 1
    assert "error: uv.lock: naip-llm is 0.2.1" in bad.stderr


def test_a_naip_requirement_outside_the_workspace_fails(repo: Path) -> None:
    pyproject = repo / "packages" / "naip-llm" / "pyproject.toml"
    text = pyproject.read_text()
    marker = "[project]\n"
    pyproject.write_text(text.replace(marker, marker + 'dependencies = ["naip-obs>=0.4", "naip-confg>=0.1"]\n', 1))
    problems = ver.verify(repo)
    assert any("naip-confg" in p and "not a package in this workspace" in p for p in problems)
    assert not any("naip-obs" in p and "not a package" in p for p in problems)
