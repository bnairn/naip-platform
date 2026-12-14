"""The standard-library core: readers, require, redacted, in_cloud."""

from __future__ import annotations

import pytest

from naip.config import (
    SECRET_SUFFIXES,
    ConfigError,
    env_bool,
    env_float,
    env_int,
    env_list,
    env_str,
    in_cloud,
    is_secret,
    redacted,
    require,
)


def test_version_matches_pyproject():
    import tomllib
    from pathlib import Path

    from naip.config import __version__

    pyproject = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == pyproject["project"]["version"] == "0.1.0"


def test_core_imports_nothing_outside_the_standard_library():
    import subprocess
    import sys

    code = ("import sys, naip.config; "
            "bad = sorted(m for m in sys.modules if m.split('.')[0] in {'pydantic', 'pydantic_settings', 'dotenv'}); "
            "print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_env_str_default_when_unset_or_blank():
    assert env_str("X", environ={}) is None
    assert env_str("X", "d", environ={}) == "d"
    assert env_str("X", "d", environ={"X": "   "}) == "d"
    assert env_str("X", "d", environ={"X": " v \n"}) == "v"


def test_env_str_reads_os_environ(monkeypatch):
    monkeypatch.setenv("NAIP_CONFIG_TEST_VAR", "from-env")
    assert env_str("NAIP_CONFIG_TEST_VAR") == "from-env"
    monkeypatch.delenv("NAIP_CONFIG_TEST_VAR")
    assert env_str("NAIP_CONFIG_TEST_VAR", "gone") == "gone"


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "On"])
def test_env_bool_true(raw):
    assert env_bool("B", environ={"B": raw}) is True


@pytest.mark.parametrize("raw", ["0", "false", "No", "OFF"])
def test_env_bool_false(raw):
    assert env_bool("B", True, environ={"B": raw}) is False


def test_env_bool_default_and_error_names_variable():
    assert env_bool("B", environ={}) is False
    assert env_bool("B", True, environ={"B": ""}) is True
    with pytest.raises(ConfigError, match=r"^B='maybe': expected"):
        env_bool("B", environ={"B": "maybe"})


def test_env_int_and_float():
    assert env_int("N", environ={}) is None
    assert env_int("N", 2, environ={"N": " 7 "}) == 7
    assert env_float("F", 600.0, environ={}) == 600.0
    assert env_float("F", environ={"F": "1.5"}) == 1.5
    with pytest.raises(ConfigError, match=r"^N='seven': expected an integer"):
        env_int("N", environ={"N": "seven"})
    with pytest.raises(ConfigError, match=r"^F='fast': expected a number"):
        env_float("F", environ={"F": "fast"})


def test_config_error_is_a_value_error():
    with pytest.raises(ValueError):
        env_int("N", environ={"N": "x"})


def test_env_list():
    assert env_list("L", environ={}) == []
    default = ("a",)
    got = env_list("L", default, environ={})
    assert got == ["a"]
    got.append("b")
    assert default == ("a",)
    assert env_list("L", environ={"L": " a, b ,,c ,"}) == ["a", "b", "c"]


def test_require_lists_every_missing_variable():
    with pytest.raises(ConfigError) as info:
        require("A", "B", environ={})
    assert info.value.missing == ("A", "B")
    assert str(info.value) == "missing required environment variables: A, B"


def test_require_returns_values_and_treats_blank_as_missing():
    assert require("A", "B", environ={"A": "1", "B": " 2 "}) == {"A": "1", "B": "2"}
    with pytest.raises(ConfigError) as info:
        require("A", "B", environ={"A": "1", "B": " "})
    assert info.value.missing == ("B",)
    assert str(info.value) == "missing required environment variable: B"


def test_secret_patterns():
    # The patterns, listed: a change here is a change to what startup logs can show.
    assert SECRET_SUFFIXES == ("KEY", "PASSWORD", "SECRET", "TOKEN", "WEBHOOK")
    secret = ["ANTHROPIC_API_KEY", "openrouter_api_key", "NEO4J_PASSWORD", "neo4j_password", "LANGFUSE_SECRET_KEY",
              "JWT_SECRET", "NAIP_EVENTS_TOKEN", "Ntfy_Token", "NAIP_ALERT_SLACK_WEBHOOK", "password", "KEY", "token"]
    plain = ["NEO4J_URI", "NEO4J_USERNAME", "KEYBOARD_LAYOUT", "TOKENIZER", "MONKEY", "LANGFUSE_PUBLIC", "APP_ENV",
             "SECRETARY", "PASSWORD_POLICY_URL"]
    assert [k for k in secret if not is_secret(k)] == []
    assert [k for k in plain if is_secret(k)] == []


def test_redacted_masks_secret_values_only():
    config = {"NEO4J_URI": "bolt://db", "NEO4J_PASSWORD": "fake-pass", "api_key": "fake-key",
              "NAIP_EVENTS_TOKEN": None, "LANGFUSE_SECRET_KEY": "", "limit": 3}
    out = redacted(config)
    assert out == {"NEO4J_URI": "bolt://db", "NEO4J_PASSWORD": "***", "api_key": "***",
                   "NAIP_EVENTS_TOKEN": None, "LANGFUSE_SECRET_KEY": "", "limit": 3}
    assert config["NEO4J_PASSWORD"] == "fake-pass"  # a copy, not in place


def test_in_cloud():
    assert in_cloud(environ={}) is False
    assert in_cloud(environ={"K_SERVICE": "ari-api"}) is True
    assert in_cloud(environ={"CLOUD_RUN_JOB": "nightly"}) is True
    assert in_cloud(environ={"K_SERVICE": ""}) is False
