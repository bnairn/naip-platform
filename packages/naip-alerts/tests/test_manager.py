"""Dedupe, quiet hours, routing, history, and from_env. No live network."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from naip.alerts import (
    Alert,
    AlertManager,
    InMemoryHistoryStore,
    JsonlHistoryStore,
    MemoryChannel,
    QuietHours,
    Route,
    Severity,
)
from naip.alerts._http import HttpResponse
from naip.alerts.model import DeliveryResult

LA = ZoneInfo("America/Los_Angeles")
T0 = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
CANARY = "user-secret-phrase"

_ALERT_ENV = (
    "NAIP_ALERT_NTFY_URL", "NAIP_ALERT_NTFY_TOKEN", "NAIP_ALERT_SLACK_WEBHOOK", "NAIP_ALERT_HISTORY_PATH",
    "NAIP_ALERT_QUIET_HOURS", "NAIP_ALERT_TZ", "NAIP_SERVICE", "NAIP_WORKLOAD", "K_SERVICE",
)


class Clock:
    def __init__(self, when: datetime) -> None:
        self.when = when

    def __call__(self) -> datetime:
        return self.when

    def advance(self, delta: timedelta) -> None:
        self.when += delta


class Boom:
    name = "boom"

    def send(self, alert: Alert) -> DeliveryResult:
        raise RuntimeError(CANARY)


def clear_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ALERT_ENV:
        monkeypatch.delenv(name, raising=False)


def test_version() -> None:
    import tomllib
    from pathlib import Path

    from naip.alerts import __version__

    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert __version__ == pyproject["project"]["version"]


def test_alert_rejects_blank_key_title_and_a_string_of_tags() -> None:
    with pytest.raises(ValueError):
        Alert(key="  ", title="T")
    with pytest.raises(ValueError):
        Alert(key="k", title=" ")
    with pytest.raises(TypeError):
        Alert(key="k", title="T", tags="disk")  # type: ignore[arg-type]
    assert Severity.parse("CRITICAL") is Severity.CRITICAL
    with pytest.raises(ValueError):
        Severity.parse("fatal")


def test_cooldown_counts_suppressions_and_resets_after_the_window() -> None:
    clock = Clock(T0)
    memory = MemoryChannel()
    mgr = AlertManager([memory], clock=clock)
    assert mgr.cooldown == timedelta(hours=6)

    first = mgr.send("disk", "Disk full", message=CANARY, severity="warning")
    assert first.delivered and first.suppressed_count == 0 and not first.suppressed
    assert memory.sent[0].content_free is True
    assert mgr.history.recent()[0].message == ""
    assert CANARY not in mgr.history.recent()[0].to_dict()["message"]

    clock.advance(timedelta(hours=1))
    second = mgr.send("disk", "Disk full", severity=Severity.WARNING)
    assert second.suppressed and second.reason == "cooldown" and second.suppressed_count == 1
    clock.advance(timedelta(hours=1))
    third = mgr.send("disk", "Disk full")
    assert third.suppressed_count == 2 and len(memory.sent) == 1

    clock.advance(timedelta(hours=6))  # 8h after the delivery: the 6h window has passed
    fourth = mgr.send("disk", "Disk full")
    assert fourth.delivered and fourth.suppressed_count == 2 and len(memory.sent) == 2


def test_per_call_cooldown_and_exact_boundary() -> None:
    clock = Clock(T0)
    memory = MemoryChannel()
    mgr = AlertManager([memory], clock=clock)
    mgr.send("disk", "Disk full")
    clock.advance(timedelta(minutes=10))
    assert mgr.send("disk", "Disk full", cooldown=timedelta(minutes=5)).delivered
    assert mgr.send("disk", "Disk full", cooldown=0).delivered
    clock.advance(timedelta(hours=6))
    assert mgr.send("disk", "Disk full").delivered
    assert len(memory.sent) == 4


def test_failed_delivery_still_cools_down_so_a_down_webhook_is_not_hammered() -> None:
    clock = Clock(T0)

    class Down:
        name = "down"

        def __init__(self) -> None:
            self.calls = 0

        def send(self, alert: Alert) -> DeliveryResult:
            self.calls += 1
            return DeliveryResult(channel="down", ok=False, status_code=503, detail="HTTP 503")

    down = Down()
    mgr = AlertManager([down], clock=clock)
    first = mgr.send("disk", "Disk full")
    assert first.reason == "delivery_failed" and not first.delivered and down.calls == 1
    clock.advance(timedelta(minutes=1))
    assert mgr.send("disk", "Disk full").reason == "cooldown"
    assert down.calls == 1


def test_one_channel_failing_does_not_drop_the_other(caplog: pytest.LogCaptureFixture) -> None:
    memory = MemoryChannel()
    mgr = AlertManager([Boom(), memory])
    with caplog.at_level(logging.WARNING, logger="naip.alerts"):
        result = mgr.send("disk", "Disk full", message=CANARY, content_free=False)
    assert result.delivered and memory.sent and result.results[0].detail == "RuntimeError"
    assert CANARY not in caplog.text
    assert "boom" in caplog.text


def test_wraparound_quiet_hours_hold_warnings_and_let_critical_through() -> None:
    quiet = QuietHours(22, 7, LA)
    assert not quiet.contains(datetime(2026, 12, 13, 21, 59, tzinfo=LA))
    assert quiet.contains(datetime(2026, 12, 13, 22, 0, tzinfo=LA))
    assert quiet.contains(datetime(2026, 12, 14, 6, 30, tzinfo=LA))
    assert not quiet.contains(datetime(2026, 12, 14, 7, 0, tzinfo=LA))
    assert not quiet.contains(datetime(2026, 12, 13, 12, 0, tzinfo=LA))

    day = QuietHours(9, 17, "UTC")
    assert day.contains(datetime(2026, 12, 13, 9, 0, tzinfo=UTC))
    assert day.contains(datetime(2026, 12, 13, 16, 59, tzinfo=UTC))
    assert not day.contains(datetime(2026, 12, 13, 17, 0, tzinfo=UTC))
    assert not day.contains(datetime(2026, 12, 13, 8, 59, tzinfo=UTC))
    assert not QuietHours(9, 9, "UTC").contains(datetime(2026, 12, 13, 9, tzinfo=UTC))
    with pytest.raises(ValueError):
        QuietHours(24, 7, "UTC")

    minutes = QuietHours.parse("22:30-07:15", "UTC")
    assert minutes.contains(datetime(2026, 12, 13, 22, 30, tzinfo=UTC))
    assert not minutes.contains(datetime(2026, 12, 13, 22, 29, tzinfo=UTC))
    assert minutes.contains(datetime(2026, 12, 14, 7, 14, tzinfo=UTC))
    assert not minutes.contains(datetime(2026, 12, 14, 7, 15, tzinfo=UTC))

    memory = MemoryChannel()
    mgr = AlertManager([memory], quiet_hours=quiet)
    night = datetime(2026, 12, 13, 23, 0, tzinfo=LA)
    held = mgr.send(Alert(key="warn", title="Warn", severity=Severity.WARNING), now=night)
    assert held.suppressed and held.reason == "quiet_hours" and held.suppressed_count == 1
    assert memory.sent == []

    page = mgr.send(Alert(key="down", title="Down", severity=Severity.CRITICAL), now=night)
    assert page.delivered and memory.sent[0].key == "down"
    again = mgr.send(Alert(key="down", title="Down", severity=Severity.CRITICAL), now=night + timedelta(minutes=5))
    assert again.reason == "cooldown" and len(memory.sent) == 1

    morning = datetime(2026, 12, 14, 7, 0, tzinfo=LA)
    released = mgr.send(Alert(key="warn", title="Warn", severity=Severity.WARNING), now=morning)
    assert released.delivered and released.suppressed_count == 1


def test_critical_can_be_held_when_allow_critical_is_off() -> None:
    memory = MemoryChannel()
    quiet = QuietHours(22, 7, LA, allow_critical=False)
    mgr = AlertManager([memory], quiet_hours=quiet, cooldown=0)
    night = datetime(2026, 12, 13, 23, 0, tzinfo=LA)
    result = mgr.send(Alert(key="down", title="Down", severity="critical"), now=night)
    assert result.reason == "quiet_hours" and memory.sent == []


def test_routes_by_severity_and_tag() -> None:
    info = MemoryChannel("info")
    page = MemoryChannel("page")
    mgr = AlertManager(routes=[Route(info), Route(page, min_severity=Severity.CRITICAL)])
    mgr.send("a", "Notice", severity="warning")
    assert [item.key for item in info.sent] == ["a"] and page.sent == []
    mgr.send("b", "Down", severity="critical")
    assert page.sent[0].key == "b" and len(info.sent) == 2

    tagged = MemoryChannel("tagged")
    routed = AlertManager(routes=[Route(tagged, tags=frozenset({"pager"}))])
    missed = routed.send("c", "Notice", tags=["other"])
    assert missed.reason == "unrouted" and tagged.sent == []
    assert routed.send("d", "Page", tags=["pager"], cooldown=0).delivered
    assert tagged.sent[0].key == "d"


def test_jsonl_history_survives_a_new_process_and_keeps_the_cooldown(tmp_path) -> None:
    path = tmp_path / "nested" / "alerts.jsonl"
    memory = MemoryChannel()
    mgr = AlertManager([memory], history=JsonlHistoryStore(path), clock=lambda: T0)
    sent = mgr.send("disk", "Disk full", message=CANARY, severity="warning", content_free=False,
                    metadata={"spindle": 90})
    assert sent.record.message == CANARY and sent.record.metadata == {"spindle": 90}

    reloaded = JsonlHistoryStore(path)
    row = reloaded.recent()[0]
    assert row.key == "disk" and row.message == CANARY and row.metadata == {"spindle": 90}
    assert row.delivered and row.severity == "warning"

    later = AlertManager([MemoryChannel()], history=JsonlHistoryStore(path), clock=lambda: T0 + timedelta(hours=1))
    suppressed = later.send("disk", "Disk full", severity="warning")
    assert suppressed.reason == "cooldown" and suppressed.suppressed_count == 1

    store = JsonlHistoryStore(path)
    assert [item.reason for item in store.recent(key="disk")] == ["", "cooldown"]
    assert store.recent(key="other") == []
    assert store.recent(limit=1)[0].reason == "cooldown"
    since = store.recent(since=T0 + timedelta(minutes=30), key="disk")
    assert [item.reason for item in since] == ["cooldown"]
    assert CANARY in path.read_text(encoding="utf-8")


def test_send_puts_click_and_actions_on_the_alert() -> None:
    memory = MemoryChannel()
    mgr = AlertManager([memory], clock=lambda: T0)
    mgr.send("presence", "N68TP up", content_free=False, click="https://globe.example/?icao=a835af",
             actions="view, Track, https://globe.example/?icao=a835af")
    assert memory.sent[0].click == "https://globe.example/?icao=a835af"
    assert memory.sent[0].actions == "view, Track, https://globe.example/?icao=a835af"
    with pytest.raises(TypeError, match="not both"):
        mgr.send(memory.sent[0], click="https://status.example")


def test_content_free_history_does_not_store_the_message(tmp_path) -> None:
    path = tmp_path / "alerts.jsonl"
    AlertManager([MemoryChannel()], history=JsonlHistoryStore(path), clock=lambda: T0).send(
        "disk", "Disk full", message=CANARY)
    text = path.read_text(encoding="utf-8")
    assert CANARY not in text
    assert JsonlHistoryStore(path).recent()[0].content_free is True


def test_in_memory_recent_filters() -> None:
    store = InMemoryHistoryStore()
    mgr = AlertManager([MemoryChannel()], history=store, clock=lambda: T0)
    mgr.send("a", "One")
    mgr.send("b", "Two", cooldown=0, now=T0 + timedelta(minutes=5))
    assert [row.key for row in store.recent()] == ["a", "b"]
    assert store.recent(limit=1)[0].key == "b"
    assert store.recent(limit=0) == []


def test_bad_jsonl_line_is_an_error(tmp_path) -> None:
    path = tmp_path / "alerts.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="invalid JSON"):
        JsonlHistoryStore(path).recent()


def test_send_async() -> None:
    memory = MemoryChannel()
    result = asyncio.run(AlertManager([memory]).send_async("disk", "Disk full", severity=Severity.INFO))
    assert result.delivered and memory.sent[0].title == "Disk full"


def test_from_env_wires_channels_history_and_quiet_hours(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    clear_env(monkeypatch)
    monkeypatch.setenv("NAIP_ALERT_NTFY_URL", "https://ntfy.example/naip")
    monkeypatch.setenv("NAIP_ALERT_NTFY_TOKEN", "tk_test")
    monkeypatch.setenv("NAIP_ALERT_SLACK_WEBHOOK", "https://hooks.slack.com/services/T00/B00/x")
    monkeypatch.setenv("NAIP_ALERT_HISTORY_PATH", str(tmp_path / "alerts.jsonl"))
    monkeypatch.setenv("NAIP_ALERT_QUIET_HOURS", "22:00-07:00")
    monkeypatch.setenv("NAIP_ALERT_TZ", "America/Los_Angeles")
    monkeypatch.setenv("NAIP_SERVICE", "chief-of-staff")

    calls: list[dict] = []

    def fake(method: str, url: str, *, body: bytes | None = None, headers: dict | None = None,
             timeout: float = 10) -> HttpResponse:
        calls.append({"url": url, "headers": dict(headers or {})})
        return HttpResponse(200, "")

    monkeypatch.setattr("naip.alerts._http.request", fake)
    # 07:00 UTC in December is 23:00 Pacific: inside 22:00–07:00.
    mgr = AlertManager.from_env(clock=lambda: datetime(2026, 12, 14, 7, 0, tzinfo=UTC))
    assert [route.channel.name for route in mgr.routes] == ["ntfy", "slack"]
    assert mgr.routes[0].channel.token == "tk_test"
    assert mgr.routes[0].channel.url == "https://ntfy.example/naip"
    assert isinstance(mgr.history, JsonlHistoryStore)
    assert mgr.quiet_hours is not None
    assert (mgr.quiet_hours.start_hour, mgr.quiet_hours.end_hour) == (22, 7)
    assert mgr.quiet_hours.zone == LA
    assert mgr.service == "chief-of-staff"
    assert mgr.cooldown == timedelta(hours=6)

    held = mgr.send("disk", "Disk full", severity="warning")
    assert held.reason == "quiet_hours" and calls == []
    page = mgr.send("down", "API down", severity="critical")
    assert page.delivered and {call["url"] for call in calls} == {
        "https://ntfy.example/naip", "https://hooks.slack.com/services/T00/B00/x"}
    assert calls[0]["headers"]["Authorization"] == "Bearer tk_test"
    assert JsonlHistoryStore(tmp_path / "alerts.jsonl").recent(key="down")[0].delivered


def test_from_env_defaults_to_console_and_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_env(monkeypatch)
    mgr = AlertManager.from_env()
    assert [route.channel.name for route in mgr.routes] == ["console"]
    assert isinstance(mgr.history, InMemoryHistoryStore)
    assert mgr.quiet_hours is None and mgr.service is None

    monkeypatch.setenv("NAIP_ALERT_QUIET_HOURS", "1-2")
    parsed = AlertManager.from_env()
    assert parsed.quiet_hours is not None and parsed.quiet_hours.zone == ZoneInfo("UTC")

    monkeypatch.setenv("NAIP_ALERT_TZ", "Not/AZone")
    with pytest.raises(ValueError, match="NAIP_ALERT_TZ"):
        AlertManager.from_env()
    monkeypatch.setenv("NAIP_ALERT_TZ", "UTC")
    monkeypatch.setenv("NAIP_ALERT_QUIET_HOURS", "evening")
    with pytest.raises(ValueError, match="quiet hours"):
        AlertManager.from_env()


def test_send_emits_content_free_dashboard_events(monkeypatch: pytest.MonkeyPatch) -> None:
    from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter

    from naip.obs import events
    from naip.obs.settings import ObsSettings

    monkeypatch.setattr(events, "_provider", None)
    mem = InMemoryLogRecordExporter()
    events.configure_events(ObsSettings.from_env("naip-invest"), exporter=mem)
    memory = MemoryChannel()
    mgr = AlertManager([memory])
    mgr.send("disk", "Disk full", message=CANARY, severity="warning")
    mgr.send("kill-switch-drawdown", "kill switch tripped", message=CANARY, severity="critical",
             tags=("kill-switch",), cooldown=0)
    events.flush()
    recs = [dict((r.log_record if hasattr(r, "log_record") else r).attributes) for r in mem.get_finished_logs()]
    by = {r["event"]: r for r in recs}
    assert by["alert"]["name"] == "disk" and by["alert"]["status"] == "sent"
    assert by["kill"]["name"] == "kill-switch-drawdown" and by["kill"]["kind"] == "kill"
    blob = " ".join(str(v) for r in recs for v in r.values())
    assert CANARY not in blob and "Disk full" not in blob and "kill switch tripped" not in blob
    monkeypatch.setattr(events, "_provider", None)


def test_send_without_obs_events_still_delivers(monkeypatch: pytest.MonkeyPatch) -> None:
    from naip.obs import events

    monkeypatch.setattr(events, "_provider", None)
    memory = MemoryChannel()
    assert AlertManager([memory]).send("disk", "Disk full").delivered
