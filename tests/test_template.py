"""Render the template's Python files and build the generated app's settings with no .env file.

A full `copier copy` needs the network (the naip pins are GitHub archives, and copier runs `uv lock`), so this
renders the Jinja itself with the answers copier would use. The generated app's tests/test_app.py covers the
app end to end in its own CI.
"""

from __future__ import annotations

import importlib
import re
import sys
import tomllib
from pathlib import Path

import jinja2
import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template"
PIN_RE = re.compile(r'^(naip_[a-z]+): \{type: str, default: "([^"]+)"', re.MULTILINE)
PINS = dict(PIN_RE.findall((ROOT / "copier.yml").read_text(encoding="utf-8")))


def _answers(kind: str, package: str) -> dict:
    return {"app_name": "Test App", "app_slug": "test-app", "package": package, "description": "An AI app",
            "kind": kind, "llm_model": "claude-opus-5-5", "deploy": "cloudrun", "evals": True, "alerts": True, **PINS}


def _render(path: Path, answers: dict) -> str:
    return jinja2.Template(path.read_text(encoding="utf-8"), keep_trailing_newline=True).render(**answers)


def test_copier_pins_naip_config():
    assert PINS["naip_config"] == "0.1.0"
    rendered = tomllib.loads(_render(TEMPLATE / "pyproject.toml.jinja", _answers("work", "test_app")))
    deps = rendered["project"]["dependencies"]
    url = ("naip-config[settings] @ https://github.com/bnairn/naip-platform/archive/refs/tags/"
           "naip-config-v0.1.0.tar.gz#subdirectory=packages/naip-config")
    assert url in deps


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
