"""Render the template's Python files and build the generated app's settings with no .env file.

A full `copier copy` needs the network (copier runs `uv lock`, which fetches the naip packages from PyPI), so
this renders the Jinja itself with the answers copier would use. The generated app's tests/test_app.py covers
the app end to end in its own CI.
"""

from __future__ import annotations

import importlib
import re
import sys
import tomllib
from pathlib import Path

import jinja2
import pytest

import scripts.release as rel

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template"
PIN_RE = re.compile(r'^(naip_[a-z]+): \{type: str, default: "([^"]+)"', re.MULTILINE)
PINS = dict(PIN_RE.findall((ROOT / "copier.yml").read_text(encoding="utf-8")))


def _answers(kind: str, package: str) -> dict:
    return {"app_name": "Test App", "app_slug": "test-app", "package": package, "description": "An AI app",
            "kind": kind, "llm_model": "claude-opus-5-5", "deploy": "cloudrun", "evals": True, "alerts": True, **PINS}


def _render(path: Path, answers: dict) -> str:
    return jinja2.Template(path.read_text(encoding="utf-8"), keep_trailing_newline=True).render(**answers)


def _naip_requirements(rendered: dict) -> dict[str, str]:
    reqs = rendered["project"]["dependencies"] + rendered["dependency-groups"]["dev"]
    found = {}
    for req in reqs:
        if match := re.fullmatch(r"(naip-[a-z0-9]+)(\[[a-z]+\])?(.*)", req):
            found[match.group(1)] = match.group(3)
    return found


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_template_requires_the_naip_packages_from_pypi(kind):
    """Each naip package is a PyPI range, the one scripts/release.py moves on release (naip-platform#50)."""
    text = _render(TEMPLATE / "pyproject.toml.jinja", _answers(kind, "test_app"))
    assert "github.com" not in text and "allow-direct-references" not in text
    rendered = tomllib.loads(text)
    found = _naip_requirements(rendered)
    assert sorted(found) == ["naip-alerts", "naip-config", "naip-cost", "naip-evals", "naip-llm", "naip-obs"]
    for package, spec in found.items():
        assert spec == rel.version_range(PINS[package.replace("-", "_")]), package
    assert found["naip-obs"] == f">={PINS['naip_obs']},<0.{int(PINS['naip_obs'].split('.')[1]) + 1}"
    assert ("naip-config[settings]" + found["naip-config"]) in rendered["project"]["dependencies"]
    # NP-0004's cooldown would hide a naip release for a week; every naip package is exempt.
    uv = rendered["tool"]["uv"]
    assert uv["exclude-newer"] == "7 days"
    assert uv["exclude-newer-package"] == dict.fromkeys(found, False)


def test_copier_pins_are_released_versions():
    """The template's defaults are the workspace's current versions, so a new app starts on the latest release."""
    versions = {p.name: p.version for p in rel.discover_packages(ROOT)}
    assert {k.replace("_", "-"): v for k, v in PINS.items()} == {
        name: versions[name] for name in ("naip-obs", "naip-cost", "naip-llm", "naip-evals", "naip-alerts", "naip-config")
    }


def test_version_range_macro_handles_1x():
    text = _render(TEMPLATE / "pyproject.toml.jinja", {**_answers("work", "test_app"), "naip_obs": "1.2.0"})
    assert _naip_requirements(tomllib.loads(text))["naip-obs"] == rel.version_range("1.2.0") == ">=1.2.0,<2"


@pytest.mark.parametrize("kind", ["work", "personal"])
def test_rendered_python_compiles(kind):
    answers = _answers(kind, "test_app")
    files = sorted((TEMPLATE / "src").rglob("*.py.jinja")) + sorted((TEMPLATE / "tests").glob("*.py*.jinja"))
    assert len(files) >= 5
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
