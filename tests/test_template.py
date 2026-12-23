"""Render the template and run the generated app's tests, offline.

A full `copier copy` needs the network (copier runs `uv lock`, which fetches the naip packages from PyPI), so
this renders the Jinja itself with the answers copier would use, names included (a file whose name renders
empty is left out, as copier does). The generated tests then run against this workspace's packages, which are
the versions `copier.yml` pins (test_copier_pins_are_released_versions).
"""

from __future__ import annotations

import importlib
import itertools
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import jinja2
import pytest

import scripts.release as rel

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template"
PIN_RE = re.compile(r'^(naip_[a-z_]+): \{type: str, default: "([^"]+)"', re.MULTILINE)
PINS = dict(PIN_RE.findall((ROOT / "copier.yml").read_text(encoding="utf-8")))
BASE = ["naip-alerts", "naip-config", "naip-cost", "naip-evals", "naip-llm", "naip-obs"]
EXTRAS = {"embeddings": "naip-embeddings", "kg_schema": "naip-kg-schema", "agent": "naip-agent-kit"}


def _answers(kind: str, package: str, **extras: bool) -> dict:
    return {"app_name": "Test App", "app_slug": "test-app", "package": package, "description": "An AI app",
            "kind": kind, "llm_model": "claude-opus-5-5", "deploy": "cloudrun", "gcp_project": "test-project",
            "region": "us-west1", "github_repo": "bnairn/test-app", "op_vault": "VAULT", "evals": True, "alerts": True,
            **dict.fromkeys(EXTRAS, False), **extras, **PINS}


def _render(path: Path, answers: dict) -> str:
    return jinja2.Template(path.read_text(encoding="utf-8"), keep_trailing_newline=True).render(**answers)


def _naip_requirements(rendered: dict) -> dict[str, str]:
    reqs = rendered["project"]["dependencies"] + rendered["dependency-groups"]["dev"]
    found = {}
    for req in reqs:
        if match := re.fullmatch(r"(naip-[a-z0-9-]+)(\[[a-z]+\])?([<>=].*)", req):
            found[match.group(1)] = match.group(3)
    return found


@pytest.mark.parametrize(("kind", "extras"), [("work", False), ("personal", False), ("work", True)])
def test_template_requires_the_naip_packages_from_pypi(kind, extras):
    """Each naip package is a PyPI range, the one scripts/release.py moves on release (naip-platform#50)."""
    text = _render(TEMPLATE / "pyproject.toml.jinja", _answers(kind, "test_app", **dict.fromkeys(EXTRAS, extras)))
    assert "github.com" not in text and "allow-direct-references" not in text
    rendered = tomllib.loads(text)
    found = _naip_requirements(rendered)
    assert sorted(found) == sorted(BASE + (list(EXTRAS.values()) if extras else []))
    for package, spec in found.items():
        assert spec == rel.version_range(PINS[package.replace("-", "_")]), package
    assert found["naip-obs"] == f">={PINS['naip_obs']},<0.{int(PINS['naip_obs'].split('.')[1]) + 1}"
    assert ("naip-config[settings]" + found["naip-config"]) in rendered["project"]["dependencies"]
    if extras:
        assert ("naip-embeddings[openai]" + found["naip-embeddings"]) in rendered["project"]["dependencies"]
    # NP-0004's cooldown would hide a naip release for a week; every naip package is exempt, including
    # naip-neo4j, which naip-kg-schema brings in.
    uv = rendered["tool"]["uv"]
    assert uv["exclude-newer"] == "7 days"
    assert uv["exclude-newer-package"] == dict.fromkeys(list(found) + (["naip-neo4j"] if extras else []), False)


def test_copier_pins_are_released_versions():
    """The template's defaults are the workspace's current versions, so a new app starts on the latest release."""
    versions = {p.name: p.version for p in rel.discover_packages(ROOT)}
    assert sorted(PINS) == sorted(name.replace("-", "_") for name in BASE + list(EXTRAS.values()))
    assert {k.replace("_", "-"): v for k, v in PINS.items()} == {
        name: versions[name] for name in BASE + list(EXTRAS.values())
    }


def test_version_range_macro_handles_1x():
    text = _render(TEMPLATE / "pyproject.toml.jinja", {**_answers("work", "test_app"), "naip_obs": "1.2.0"})
    assert _naip_requirements(tomllib.loads(text))["naip-obs"] == rel.version_range("1.2.0") == ">=1.2.0,<2"


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_rendered_python_compiles(kind):
    answers = _answers(kind, "test_app", **dict.fromkeys(EXTRAS, True))
    files = sorted((TEMPLATE / "src").rglob("*.py*.jinja")) + sorted((TEMPLATE / "tests").glob("*.py*.jinja"))
    assert len(files) >= 11
    for path in files:
        compile(_render(path, answers), str(path), "exec")


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_generated_settings_build_with_no_env_file(kind, tmp_path, monkeypatch):
    package = f"rendered_{kind}_app"
    target = tmp_path / "src" / package
    target.mkdir(parents=True)
    (target / "__init__.py").write_text("")
    source = TEMPLATE / "src" / "{{package}}" / "settings.py.jinja"
    (target / "settings.py").write_text(_render(source, _answers(kind, package)), encoding="utf-8")
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)                      # no .env in the working directory
    for name in ("APP_ENV", "LOG_LEVEL", "K_SERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    try:
        settings = importlib.import_module(f"{package}.settings")
        s = settings.get_settings()
        assert (s.app_env, s.log_level) == ("dev", "INFO")
        assert settings.get_settings() is s
        assert settings.service_name() == "test-app"
        monkeypatch.setenv("K_SERVICE", "test-app-svc")
        assert settings.service_name() == "test-app-svc"
    finally:
        for name in [m for m in sys.modules if m == package or m.startswith(package + ".")]:
            del sys.modules[name]


def _render_app(answers: dict, dest: Path) -> list[str]:
    """Write the generated app to `dest` as copier would (without its answers file and `uv lock` task)."""
    written = []
    for src in sorted(p for p in TEMPLATE.rglob("*") if p.is_file()):
        rel_path = src.relative_to(TEMPLATE)
        if "_copier_conf" in str(rel_path):
            continue
        parts = [jinja2.Template(part).render(**answers) for part in rel_path.parts]
        templated = parts[-1].endswith(".jinja")
        if templated:
            parts[-1] = parts[-1].removesuffix(".jinja")
        if not all(parts):
            continue                             # a name that renders empty: copier leaves the file out
        out = dest.joinpath(*parts)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_render(src, answers) if templated else src.read_text(encoding="utf-8"), encoding="utf-8")
        written.append("/".join(parts))
    return written


def _run(cmd: list[str], cwd: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NAIP_", "COV_", "PYTEST_"))}
    env["PYTHONPATH"] = str(cwd / "src")
    proc = subprocess.run(cmd, check=False, cwd=cwd, env=env, capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, f"{' '.join(cmd[2:])} failed:\n{proc.stdout}\n{proc.stderr}"


COMBINATIONS = [("work", *flags) for flags in itertools.product([False, True], repeat=3)] + [
    ("personal", True, True, True)]


@pytest.mark.parametrize(("kind", "embeddings", "kg_schema", "agent"), COMBINATIONS)
def test_generated_app_passes_its_own_tests_and_lint(kind, embeddings, kg_schema, agent, tmp_path):
    """Each combination of the optional packages renders an app whose ruff check and tests pass, as its CI runs them."""
    flags = {"embeddings": embeddings, "kg_schema": kg_schema, "agent": agent}
    package = f"app_{kind}_{''.join(str(int(v)) for v in flags.values())}"
    app = tmp_path / "app"
    written = _render_app(_answers(kind, package, **flags), app)
    for flag, module, test in [("embeddings", "embeddings", "test_embeddings"), ("kg_schema", "schema", "test_schema"),
                               ("agent", "agent", "test_agent")]:
        assert (f"src/{package}/{module}.py" in written) is flags[flag]
        assert (f"tests/{test}.py" in written) is flags[flag]
    assert "tests/test_app.py" in written and "tests/test_evals.py" in written
    env_example = (app / ".env.example").read_text(encoding="utf-8")
    assert ("NAIP_EMBED_PROVIDER=" in env_example) is embeddings
    assert ("NEO4J_URI=" in env_example) is kg_schema
    _run([sys.executable, "-m", "ruff", "check", "--no-cache", "."], app)
    _run([sys.executable, "-m", "coverage", "run", "--data-file=.coverage", "-m", "pytest", "-q",
          "-p", "no:cacheprovider", "tests"], app)
    _run([sys.executable, "-m", "coverage", "report", "--data-file=.coverage", "--fail-under=70"], app)


def _env_keys(text: str) -> list[str]:
    return [line.split("=", 1)[0] for line in text.splitlines() if line and not line.startswith("#")]


# naip-control's audit: an `op://` reference, or a value whose name says secret must be empty.
SECRET_NAME = re.compile(r"(?i)(secret|passw(?:or)?d|token|api_?key|private_?key|webhook)")


@pytest.mark.parametrize(("kind", "deploy", "flags"), [
    ("work", "cloudrun", False), ("work", "none", True), ("personal", "none", True), ("personal", "cloudrun", False)])
def test_generated_app_has_the_standard_files(kind, deploy, flags, tmp_path):
    """ARCHITECTURE.md, decisions/, .env.op, /health, a coverage floor and a secret scan (naip-platform#141)."""
    answers = {**_answers(kind, "test_app", **dict.fromkeys(EXTRAS, flags)), "deploy": deploy}
    written = _render_app(answers, tmp_path)
    for path in ("ARCHITECTURE.md", "decisions/0001-template.md", ".env.op", ".github/workflows/secrets.yml"):
        assert path in written, path
    arch = (tmp_path / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert ("Cloud Run in `test-project`" in arch) is (deploy == "cloudrun")
    assert "{{" not in arch and "{%" not in arch
    decision = (tmp_path / "decisions/0001-template.md").read_text(encoding="utf-8")
    assert f"| deploy | {deploy} |" in decision and "an untagged commit" in decision
    # copier doesn't trim block tags: a false `{% if %}` on its own line would leave a blank line that splits a table.
    for text in (arch, decision):
        assert "|\n\n|" not in text and "\n\n\n" not in text

    example = (tmp_path / ".env.example").read_text(encoding="utf-8")
    env_op = (tmp_path / ".env.op").read_text(encoding="utf-8")
    assert _env_keys(env_op) == _env_keys(example)
    assert "\n\n\n" not in env_op
    for line in env_op.splitlines():
        if line and not line.startswith("#") and SECRET_NAME.search(line.split("=", 1)[0]):
            value = line.split("=", 1)[1]
            assert value == "" or value == f"op://VAULT/test-app/{line.split('=', 1)[0]}", line
    assert f"{'ANTHROPIC' if kind == 'work' else 'OPENROUTER'}_API_KEY=op://VAULT/test-app/" in env_op
    assert "VAULT is a placeholder" in env_op
    assert "**Before the first `op run`:**" in (tmp_path / "README.md").read_text(encoding="utf-8")

    app_py = (tmp_path / "src/test_app/app.py").read_text(encoding="utf-8")
    assert '@api.get("/health")' in app_py and "def health(" in app_py
    ci = (tmp_path / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "coverage report --fail-under=70" in ci and "coverage run -m pytest" in ci
    assert "coverage" in "".join(tomllib.loads((tmp_path / "pyproject.toml").read_text())["dependency-groups"]["dev"])
    scan = (tmp_path / ".github/workflows/secrets.yml").read_text(encoding="utf-8")
    assert re.search(r"gitleaks/gitleaks-action@[0-9a-f]{40}\b", scan)
    assert "fetch-depth: 0" in scan and "pull-requests: read" in scan


def test_named_vault_drops_the_placeholder_notes(tmp_path):
    _render_app({**_answers("work", "test_app"), "op_vault": "Apps"}, tmp_path)
    env_op = (tmp_path / ".env.op").read_text(encoding="utf-8")
    assert "ANTHROPIC_API_KEY=op://Apps/test-app/ANTHROPIC_API_KEY" in env_op
    assert "placeholder" not in env_op
    assert "Before the first" not in (tmp_path / "README.md").read_text(encoding="utf-8")


def test_skip_if_exists_lists_files_the_template_writes():
    """`copier update` leaves these to the app; each must be a file the template renders."""
    copier_yml = (ROOT / "copier.yml").read_text(encoding="utf-8")
    block = re.search(r"^_skip_if_exists:\n((?:  - .+\n)+)", copier_yml, re.MULTILINE)
    assert block
    skipped = [line.strip()[2:] for line in block.group(1).splitlines()]
    assert skipped == ["ARCHITECTURE.md", "decisions/0001-template.md", ".env.op"]
    for path in skipped:
        assert (TEMPLATE / f"{path}.jinja").is_file(), path
