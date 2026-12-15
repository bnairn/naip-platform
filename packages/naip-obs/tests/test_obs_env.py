"""naip-obs reads its settings through naip-config: which variables, and the parsing it keeps from before."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from naip.config import names
from naip.obs.settings import ObsSettings

SRC = Path(__file__).resolve().parents[1] / "src"

READS = {
    names.K_SERVICE, names.CLOUD_RUN_JOB, names.NAIP_SERVICE, names.NAIP_WORKLOAD, names.NAIP_ENV,
    names.NAIP_TRACE_SINK, names.NAIP_CAPTURE_PAYLOADS, names.NAIP_FLUSH_ON_RUN_END,
    names.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, names.LANGFUSE_BASE_URL, names.LANGFUSE_PUBLIC_KEY,
    names.LANGFUSE_SECRET_KEY, names.NAIP_EVENTS_ENDPOINT, names.NAIP_EVENTS_USER, names.NAIP_EVENTS_TOKEN,
}


def _sources() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py")))


def test_reads_exactly_these_variables_through_naip_config():
    text = _sources()
    assert not re.search(r"\bos\.environ\b|\bgetenv\b", text)
    assert set(re.findall(r"\bnames\.([A-Z][A-Z0-9_]*)\b", text)) == READS
    assert READS <= set(names.ALL_NAMES)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in READS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.mark.parametrize("value", ["maybe", "enabled", "2"])
def test_an_unrecognised_boolean_is_false_not_an_error(env, value):
    # Kept from before naip-config: naip.config.env_bool would raise ConfigError here.
    env.setenv(names.NAIP_CAPTURE_PAYLOADS, value)
    env.setenv(names.CLOUD_RUN_JOB, "nightly")
    env.setenv(names.NAIP_FLUSH_ON_RUN_END, value)
    s = ObsSettings.from_env()
    assert s.capture_payloads is False
    assert s.serverless is False


def test_booleans_and_defaults(env):
    env.setenv(names.NAIP_CAPTURE_PAYLOADS, " Yes ")
    s = ObsSettings.from_env()
    assert (s.capture_payloads, s.serverless, s.service, s.environment, s.sink) == (True, False, "app", "local", "none")
    env.setenv(names.CLOUD_RUN_JOB, "nightly")
    s = ObsSettings.from_env()
    assert (s.serverless, s.service, s.workload, s.environment) == (True, "nightly", "nightly", "production")


def test_blank_values_count_as_unset(env):
    # naip-config treats a blank value as unset. The optional fields were already falsy for "" and every
    # reader only tests them for truth, so the one visible difference is a blank NAIP_FLUSH_ON_RUN_END in a
    # Cloud Run job: it now takes the job default (on) where it used to read as off.
    for name in (names.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT, names.LANGFUSE_PUBLIC_KEY, names.NAIP_EVENTS_TOKEN,
                 names.NAIP_FLUSH_ON_RUN_END, names.NAIP_TRACE_SINK):
        env.setenv(name, "  ")
    env.setenv(names.CLOUD_RUN_JOB, "nightly")
    s = ObsSettings.from_env()
    assert (s.otlp_endpoint, s.langfuse_public_key, s.events_token, s.sink) == (None, None, None, "none")
    assert s.serverless is True


def test_langfuse_sink_and_values_are_stripped(env):
    env.setenv(names.LANGFUSE_PUBLIC_KEY, "pk-fake\n")
    env.setenv(names.LANGFUSE_SECRET_KEY, "sk-fake")
    env.setenv(names.LANGFUSE_BASE_URL, "https://langfuse.example/")
    s = ObsSettings.from_env()
    assert (s.sink, s.langfuse_public_key, s.langfuse_base_url) == ("langfuse", "pk-fake", "https://langfuse.example")
