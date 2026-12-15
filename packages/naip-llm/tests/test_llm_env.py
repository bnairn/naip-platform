"""naip-llm reads its settings through naip-config: which variables, and how they parse. No network."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from naip.config import names
from naip.llm import LLM, OpenAIBackend
from naip.llm import client as client_module

SRC = Path(__file__).resolve().parents[1] / "src"

READS = {
    names.NAIP_LLM_BACKEND, names.NAIP_LLM_MODEL, names.NAIP_LLM_FALLBACK_MODELS, names.NAIP_LLM_EFFORT,
    names.NAIP_LLM_TIMEOUT, names.NAIP_LLM_MAX_RETRIES, names.NAIP_LLM_BASE_URL, names.NAIP_WORKLOAD,
    names.OPENROUTER_BASE_URL, names.OPENROUTER_API_KEY,
}


def _sources() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py")))


def test_reads_exactly_these_variables_through_naip_config():
    text = _sources()
    assert not re.search(r"\bos\.environ\b|\bgetenv\b", text)
    assert set(re.findall(r"\bnames\.([A-Z][A-Z0-9_]*)\b", text)) == READS
    assert READS <= set(names.ALL_NAMES)


class RecordingBackend:
    name = "anthropic"

    def __init__(self, client=None, **kw):
        self.kw = kw


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in READS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(client_module, "AnthropicBackend", RecordingBackend)
    return monkeypatch


def test_defaults(env):
    llm = LLM.from_env()
    assert llm.backend.kw == {"max_retries": 2, "timeout": 600.0}
    assert isinstance(llm.backend.kw["timeout"], float)
    assert (llm.model, llm.fallback_models, llm.effort, llm.app) == ("claude-opus-5-5", [], None, None)


def test_timeout_retries_and_blank_values(env):
    env.setenv(names.NAIP_LLM_TIMEOUT, " 30 ")
    env.setenv(names.NAIP_LLM_MAX_RETRIES, "5")
    env.setenv(names.NAIP_LLM_BACKEND, " ")      # blank is unset: the anthropic default
    env.setenv(names.NAIP_LLM_EFFORT, "")
    env.setenv(names.NAIP_LLM_FALLBACK_MODELS, " , a ,, b ")
    llm = LLM.from_env()
    assert llm.backend.kw == {"max_retries": 5, "timeout": 30.0}
    assert (llm.effort, llm.fallback_models) == (None, ["a", "b"])


@pytest.mark.parametrize(("name", "value"), [(names.NAIP_LLM_TIMEOUT, "soon"), (names.NAIP_LLM_MAX_RETRIES, "2.5")])
def test_a_bad_number_still_raises_value_error(env, name, value):
    # Before naip-config this was float()/int()'s ValueError; ConfigError is a ValueError that names the variable.
    env.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        LLM.from_env()


def test_openrouter_reads_its_url_and_key(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(names.OPENROUTER_BASE_URL, raising=False)
    monkeypatch.setenv(names.OPENROUTER_API_KEY, "fake-key")
    backend = OpenAIBackend(name="openrouter")
    assert str(backend.client.base_url).rstrip("/") == "https://openrouter.ai/api/v1"
    assert backend.client.api_key == "fake-key"
    monkeypatch.setenv(names.OPENROUTER_BASE_URL, "https://router.example/v1")
    assert str(OpenAIBackend(name="openrouter").client.base_url).rstrip("/") == "https://router.example/v1"
