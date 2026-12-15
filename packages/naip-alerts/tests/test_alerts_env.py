"""naip-alerts reads its settings through naip-config: which variables, and blank values."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from naip.alerts import AlertManager, ConsoleChannel, HeartbeatClient, InMemoryHistoryStore
from naip.config import names

SRC = Path(__file__).resolve().parents[1] / "src"

READS = {
    names.NAIP_ALERT_NTFY_URL, names.NAIP_ALERT_NTFY_TOKEN, names.NAIP_ALERT_SLACK_WEBHOOK,
    names.NAIP_ALERT_HISTORY_PATH, names.NAIP_ALERT_QUIET_HOURS, names.NAIP_ALERT_TZ, names.NAIP_HEARTBEAT_URL,
    names.NAIP_SERVICE, names.NAIP_WORKLOAD, names.K_SERVICE,
}


def _sources() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(SRC.rglob("*.py")))


def test_reads_exactly_these_variables_through_naip_config():
    text = _sources()
    assert not re.search(r"\bos\.environ\b|\bgetenv\b", text)
    assert set(re.findall(r"\bnames\.([A-Z][A-Z0-9_]*)\b", text)) == READS
    assert READS <= set(names.ALL_NAMES)


def test_blank_and_whitespace_values_are_unset_as_before(monkeypatch: pytest.MonkeyPatch):
    # The old reader stripped every value and treated "" as unset; naip-config does the same.
    for name in READS:
        monkeypatch.setenv(name, "  ")
    monkeypatch.setenv(names.K_SERVICE, " svc ")
    mgr = AlertManager.from_env()
    assert [type(route.channel) for route in mgr.routes] == [ConsoleChannel]
    assert isinstance(mgr.history, InMemoryHistoryStore)
    assert (mgr.quiet_hours, mgr.service) == (None, "svc")
    assert HeartbeatClient.from_env().url is None
