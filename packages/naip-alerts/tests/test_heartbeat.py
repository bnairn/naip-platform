"""Heartbeat pings. The transport is faked; nothing dials out."""

import asyncio
import json
import logging

import pytest

from naip.alerts import HeartbeatClient
from naip.alerts._http import HttpError, HttpResponse
from naip.alerts.heartbeat import classify_heartbeat

UUID = "12345678-1234-5678-1234-567812345678"
HC = f"https://hc-ping.com/{UUID}"
BETTER = "https://uptime.betterstack.com/api/v1/heartbeat/tok"
GENERIC = "https://ops.example/hooks/beat"


class Capture:
    def __init__(self, status: int = 200, error: BaseException | None = None) -> None:
        self.calls: list[dict] = []
        self.status = status
        self.error = error

    def __call__(self, method: str, url: str, *, body: bytes | None = None, headers: dict | None = None,
                 timeout: float = 10) -> HttpResponse:
        self.calls.append({"method": method, "url": url, "body": body, "headers": dict(headers or {})})
        if self.error is not None:
            raise self.error
        return HttpResponse(self.status, "")


def capture(monkeypatch: pytest.MonkeyPatch, status: int = 200, error: BaseException | None = None) -> Capture:
    cap = Capture(status, error)
    monkeypatch.setattr("naip.alerts._http.request", cap)
    return cap


def test_healthchecks_start_ok_and_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    beat = HeartbeatClient(HC)
    assert beat.kind == "healthchecks"
    assert "hc-ping.com" not in repr(beat)
    assert beat.ping_start().ok
    assert beat.ping_ok().ok
    failed = beat.ping_fail(RuntimeError("disk full"))
    assert failed.ok and failed.action == "fail"
    assert [call["method"] for call in cap.calls] == ["GET", "GET", "POST"]
    assert cap.calls[0]["url"] == f"{HC}/start"
    assert cap.calls[1]["url"] == HC
    assert cap.calls[2]["url"] == f"{HC}/fail"
    assert cap.calls[2]["body"] == b"RuntimeError: disk full"


def test_better_stack_has_no_start_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    beat = HeartbeatClient(BETTER)
    assert beat.kind == "betterstack"
    start = beat.ping_start()
    assert start.skipped and start.ok and cap.calls == []
    assert beat.ping_ok().ok
    assert cap.calls[0]["method"] == "GET" and cap.calls[0]["url"] == BETTER and cap.calls[0]["body"] is None
    beat.ping_fail("down")
    assert cap.calls[-1]["method"] == "POST"
    assert cap.calls[-1]["url"] == f"{BETTER}/fail"
    assert cap.calls[-1]["body"] == b"down"


def test_generic_webhook_posts_status(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    beat = HeartbeatClient(GENERIC)
    assert beat.kind == "generic"
    with beat.track() as span:
        assert span.start is not None and span.start.action == "start"
    assert span.outcome is not None and span.outcome.action == "ok" and span.outcome.ok
    assert [json.loads(call["body"]) for call in cap.calls] == [{"status": "start"}, {"status": "ok"}]
    beat.ping_fail(RuntimeError("nope"))
    assert json.loads(cap.calls[-1]["body"]) == {"status": "fail", "error": "RuntimeError: nope"}


def test_self_hosted_uuid_and_a_start_suffix_are_healthchecks() -> None:
    url = f"https://hc.internal/ping/{UUID}/start"
    assert classify_heartbeat(url) == "healthchecks"
    assert classify_heartbeat("https://betteruptime.com/api/v1/heartbeat/tok") == "betterstack"
    assert classify_heartbeat(GENERIC) == "generic"


def test_unreachable_logs_and_does_not_fail_the_job(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    def down(*_a: object, **_k: object) -> HttpResponse:
        raise HttpError("connection refused")

    monkeypatch.setattr("naip.alerts._http.request", down)
    beat = HeartbeatClient(HC)
    with caplog.at_level(logging.WARNING, logger="naip.alerts"):
        with beat.track() as span:
            value = 1
        assert value == 1
        assert span.outcome is not None and span.outcome.ok is False
        assert span.outcome.detail == "connection refused"
        with pytest.raises(RuntimeError, match="job broke"), beat.track():
            raise RuntimeError("job broke")
    assert any("heartbeat" in record.message for record in caplog.records)
    assert HC not in caplog.text
    assert "connection refused" in caplog.text


def test_http_status_is_a_structured_failure(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    capture(monkeypatch, status=500)
    beat = HeartbeatClient(HC)
    with caplog.at_level(logging.WARNING, logger="naip.alerts"):
        result = beat.ping_ok()
    assert not result.ok and result.status_code == 500 and result.detail == "HTTP 500"
    assert "HTTP 500" in caplog.text and HC not in caplog.text


def test_decorator_sync_and_async(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    beat = HeartbeatClient(HC)

    @beat.track()
    def work() -> int:
        return 7

    assert work() == 7
    assert cap.calls[0]["url"].endswith("/start")
    assert cap.calls[1]["url"] == HC

    @beat.track
    def boom() -> None:
        raise RuntimeError("x")

    with pytest.raises(RuntimeError, match="x"):
        boom()
    assert cap.calls[-1]["url"].endswith("/fail")

    @beat.track()
    async def async_work() -> int:
        return 3

    assert asyncio.run(async_work()) == 3
    assert asyncio.run(beat.ping_ok_async()).ok

    async def tracked() -> str:
        async with beat.track() as span:
            assert span.start is not None and span.start.action == "start"
            return "done"

    assert asyncio.run(tracked()) == "done"


def test_from_env_is_a_noop_until_the_url_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NAIP_HEARTBEAT_URL", raising=False)
    beat = HeartbeatClient.from_env()
    result = beat.ping_ok()
    assert result.skipped and result.ok and result.detail == "unset"
    with beat.track() as span:
        pass
    assert span.outcome is not None and span.outcome.skipped

    monkeypatch.setenv("NAIP_HEARTBEAT_URL", BETTER)
    assert HeartbeatClient.from_env().kind == "betterstack"
    with pytest.raises(ValueError, match="http"):
        HeartbeatClient("not a url")


def test_a_passed_start_or_fail_suffix_is_not_doubled(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    beat = HeartbeatClient(f"{HC}/fail")
    beat.ping_start()
    beat.ping_ok()
    beat.ping_fail("x")
    assert cap.calls[0]["url"] == f"{HC}/start"
    assert cap.calls[1]["url"] == HC
    assert cap.calls[2]["url"] == f"{HC}/fail"
