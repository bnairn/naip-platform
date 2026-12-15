"""The pydantic-settings layer for apps."""

from __future__ import annotations

import pytest

from naip.config import ConfigError, redacted
from naip.config.settings import BaseAppSettings, Neo4jConfig, settings_for

NEO4J = {"NEO4J_URI": "bolt://localhost:7687", "NEO4J_USERNAME": "neo4j", "NEO4J_PASSWORD": "fake-pass"}
ALL_VARS = [*NEO4J, "NEO4J_DATABASE", "APP_ENV", "LOG_LEVEL", "MAX_ITERATIONS"]


class Settings(BaseAppSettings, Neo4jConfig):
    max_iterations: int = 6


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # no .env file unless a test writes one


def _set(monkeypatch, values):
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_mixin_gets_the_neo4j_fields_and_app_defaults(monkeypatch, tmp_path):
    _set(monkeypatch, NEO4J)
    assert not (tmp_path / ".env").exists()
    s = Settings()
    assert (s.neo4j_uri, s.neo4j_username, s.neo4j_password, s.neo4j_database) == (
        "bolt://localhost:7687", "neo4j", "fake-pass", "neo4j")
    assert (s.app_env, s.log_level, s.max_iterations) == ("dev", "INFO", 6)
    assert set(Settings.model_fields) == {"app_env", "log_level", "neo4j_uri", "neo4j_username", "neo4j_password",
                                          "neo4j_database", "max_iterations"}


def test_settings_for_returns_one_instance_until_cleared(monkeypatch):
    _set(monkeypatch, NEO4J)
    get_settings = settings_for(Settings)
    first = get_settings()
    assert get_settings() is first
    get_settings.cache_clear()
    monkeypatch.setenv("MAX_ITERATIONS", "9")
    second = get_settings()
    assert second is not first and second.max_iterations == 9


def test_missing_required_fields_raise_one_config_error_listing_all():
    with pytest.raises(ConfigError) as info:
        Settings()
    assert info.value.missing == ("NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD")
    assert "missing required environment variables: NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD" in str(info.value)


def test_a_bad_value_names_the_variable(monkeypatch):
    _set(monkeypatch, {**NEO4J, "MAX_ITERATIONS": "lots"})
    with pytest.raises(ConfigError, match="MAX_ITERATIONS") as info:
        Settings()
    assert info.value.missing == ()


def test_dotenv_is_read_when_present_and_environment_wins(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("NEO4J_URI=bolt://from-file\nNEO4J_USERNAME=file-user\nNEO4J_PASSWORD=fake-pass\n"
                                   "APP_ENV=staging\nUNRELATED=ignored\n", encoding="utf-8")
    monkeypatch.setenv("NEO4J_USERNAME", "env-user")
    s = Settings()
    assert (s.neo4j_uri, s.neo4j_username, s.app_env) == ("bolt://from-file", "env-user", "staging")


def test_neo4j_block_works_on_its_own(monkeypatch):
    _set(monkeypatch, {**NEO4J, "NEO4J_DATABASE": "twin"})
    assert Neo4jConfig().neo4j_database == "twin"


def test_repr_masks_secrets_and_redacted_masks_dump(monkeypatch):
    _set(monkeypatch, NEO4J)
    s = Settings()
    assert "fake-pass" not in repr(s) and "fake-pass" not in str(s)
    assert "neo4j_password='***'" in repr(s)
    assert "bolt://localhost:7687" in repr(s)
    assert redacted(s.model_dump())["neo4j_password"] == "***"
