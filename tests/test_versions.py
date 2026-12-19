"""Every package's `__version__` matches the `version` in its pyproject.toml, so a release can't ship a stale one."""

import importlib
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = sorted(path.parent for path in ROOT.glob("packages/naip-*/pyproject.toml"))


def test_packages_found() -> None:
    assert PACKAGES


@pytest.mark.parametrize("package", PACKAGES, ids=lambda path: path.name)
def test_version_matches_pyproject(package: Path) -> None:
    pyproject = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))
    # naip-kg-schema -> naip.kg_schema
    module = importlib.import_module("naip." + package.name.removeprefix("naip-").replace("-", "_"))
    assert module.__version__ == pyproject["project"]["version"]
