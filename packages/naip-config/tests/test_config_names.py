"""The canonical names match what the naip packages read, so a rename on either side fails CI."""

from __future__ import annotations

import re
from pathlib import Path

from naip.config import names

PACKAGES = Path(__file__).resolve().parents[2]
# A package reads a variable either by its constant (``names.NAIP_LLM_TIMEOUT``) or by a string literal, through
# os.environ, a local ``_env``/``_bool`` helper, or naip-config's readers (``env_str("NAIP_EMBED_MODEL")``: what
# naip-embeddings does, so it works with naip-config releases that don't have its constants).
READ_RE = re.compile(r"""\bnames\.([A-Z][A-Z0-9_]*)\b"""
                     r"""|(?:environ\.get|getenv|\b_?env(?:_str|_int|_float|_bool|_list)?|\b_bool)"""
                     r"""\(\s*["']([A-Z][A-Z0-9_]*)["']""")

# Every name, listed by hand. Changing one is a breaking change for every app that sets it.
EXPECTED = {
    "K_SERVICE", "CLOUD_RUN_JOB",
    "NAIP_SERVICE", "NAIP_WORKLOAD", "NAIP_ENV",
    "NAIP_TRACE_SINK", "NAIP_CAPTURE_PAYLOADS", "NAIP_FLUSH_ON_RUN_END", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    "LANGFUSE_BASE_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY",
    "NAIP_EVENTS_ENDPOINT", "NAIP_EVENTS_USER", "NAIP_EVENTS_TOKEN",
    "NAIP_LLM_BACKEND", "NAIP_LLM_MODEL", "NAIP_LLM_FALLBACK_MODELS", "NAIP_LLM_EFFORT", "NAIP_LLM_TIMEOUT",
    "NAIP_LLM_MAX_RETRIES", "NAIP_LLM_BASE_URL", "OPENROUTER_BASE_URL", "OPENROUTER_API_KEY",
    "NAIP_ALERT_NTFY_URL", "NAIP_ALERT_NTFY_TOKEN", "NAIP_ALERT_SLACK_WEBHOOK", "NAIP_ALERT_HISTORY_PATH",
    "NAIP_ALERT_QUIET_HOURS", "NAIP_ALERT_TZ", "NAIP_HEARTBEAT_URL",
    "NEO4J_URI", "NEO4J_USERNAME", "NEO4J_PASSWORD", "NEO4J_DATABASE",
    "NAIP_EMBED_PROVIDER", "NAIP_EMBED_MODEL", "NAIP_EMBED_DIMENSIONS", "NAIP_EMBED_BASE_URL", "NAIP_EMBED_CACHE",
    "OPENAI_API_KEY", "VOYAGE_API_KEY",
}

EXPECTED_DEFAULTS = {
    "NAIP_CAPTURE_PAYLOADS": "false",
    "LANGFUSE_BASE_URL": "https://us.cloud.langfuse.com",
    "NAIP_LLM_BACKEND": "anthropic",
    "NAIP_LLM_TIMEOUT": "600",
    "NAIP_LLM_MAX_RETRIES": "2",
    "OPENROUTER_BASE_URL": "https://openrouter.ai/api/v1",
    "NAIP_ALERT_TZ": "UTC",
    "NEO4J_DATABASE": "neo4j",
    "NAIP_EMBED_PROVIDER": "openai",
    "NAIP_EMBED_CACHE": "memory",
}


def _package_sources() -> list[Path]:
    return [p for p in sorted(PACKAGES.glob("naip-*/src/naip/**/*.py"))
            if p.relative_to(PACKAGES).parts[0] != "naip-config"]


def _names_read_by_packages() -> set[str]:
    found: set[str] = set()
    for path in _package_sources():
        found.update(constant or literal for constant, literal in READ_RE.findall(path.read_text(encoding="utf-8")))
    return found


def test_every_name_is_listed_and_each_constant_is_its_own_name():
    assert set(names.ALL_NAMES) == EXPECTED
    for name in EXPECTED:
        assert getattr(names, name) == name


def test_defaults():
    assert names.DEFAULTS == EXPECTED_DEFAULTS


def test_the_scan_sees_the_package_sources():
    # Guard the guard: if the glob or the regex stops matching, the checks below would pass vacuously.
    read = _names_read_by_packages()
    assert {"NAIP_LLM_TIMEOUT", "NAIP_ALERT_TZ", "LANGFUSE_SECRET_KEY", "NAIP_HEARTBEAT_URL",
            "OPENROUTER_API_KEY", "NAIP_EMBED_MODEL", "NAIP_EMBED_DIMENSIONS"} <= read


def test_every_variable_a_package_reads_has_a_constant():
    unknown = _names_read_by_packages() - set(names.ALL_NAMES)
    assert unknown == set(), f"add these to naip/config/names.py (and EXPECTED): {sorted(unknown)}"


def test_every_package_constant_is_still_read_by_a_package():
    stale = set(names.ALL_NAMES) - _names_read_by_packages()
    assert stale == set(), f"no naip package reads these any more: {sorted(stale)}"


def test_fixed_defaults_match_the_package_sources():
    # A string default sits on the line that reads the variable. Booleans are checked above.
    lines = [line for path in _package_sources() for line in path.read_text(encoding="utf-8").splitlines()]
    for name, default in names.DEFAULTS.items():
        if name == "NAIP_CAPTURE_PAYLOADS":
            continue
        reading = [line for line in lines if f'"{name}"' in line or re.search(rf"\bnames\.{name}\b", line)]
        assert reading, name
        assert any(re.search(rf"""["']?{re.escape(default)}["']?(?!\d)""", line) for line in reading), (name, default)
