"""Channel delivery with a fake HTTP transport. No live network."""

import base64
import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from naip.alerts import (
    Alert,
    CompositeChannel,
    ConsoleChannel,
    MemoryChannel,
    NtfyChannel,
    Severity,
    SlackWebhookChannel,
)
from naip.alerts._http import HttpError, HttpResponse, request


class Capture:
    def __init__(self, status: int = 200, error: BaseException | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.status = status
        self.error = error

    def __call__(self, method: str, url: str, *, body: bytes | None = None, headers: dict[str, str] | None = None,
                 timeout: float = 10.0) -> HttpResponse:
        self.calls.append({"method": method, "url": url, "body": body, "headers": dict(headers or {}),
                           "timeout": timeout})
        if self.error is not None:
            raise self.error
        return HttpResponse(self.status, "")


def capture(monkeypatch: pytest.MonkeyPatch, status: int = 200, error: BaseException | None = None) -> Capture:
    cap = Capture(status, error)
    monkeypatch.setattr("naip.alerts._http.request", cap)
    return cap


def test_request_posts_through_urllib(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Resp:
        status = 202

        def read(self, _n: int = -1) -> bytes:
            return b"ok"

        def __enter__(self):
            return self

        def __exit__(self, *_a: object) -> bool:
            return False

    def urlopen(req: urllib.request.Request, timeout: float = 0):
        seen["method"] = req.get_method()
        seen["url"] = req.full_url
        seen["data"] = req.data
        seen["timeout"] = timeout
        seen["auth"] = req.get_header("Authorization")
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    resp = request("POST", "https://ntfy.example/naip", body=b"hi", headers={"Authorization": "Bearer tk"}, timeout=4)
    assert resp.status == 202 and resp.body == "ok"
    assert seen == {"method": "POST", "url": "https://ntfy.example/naip", "data": b"hi", "timeout": 4,
                    "auth": "Bearer tk"}


def test_request_turns_http_and_url_errors_into_results(monkeypatch: pytest.MonkeyPatch) -> None:
    def http_error(req: urllib.request.Request, timeout: float = 0) -> None:
        raise urllib.error.HTTPError(req.full_url, 503, "no", hdrs=None, fp=io.BytesIO(b"down"))

    monkeypatch.setattr(urllib.request, "urlopen", http_error)
    assert request("GET", "https://example.test/x").status == 503

    def url_error(_req: urllib.request.Request, timeout: float = 0) -> None:
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", url_error)
    with pytest.raises(HttpError, match="timed out"):
        request("GET", "https://example.test/x")


def test_ntfy_url_forms() -> None:
    assert NtfyChannel("https://ntfy.example/naip").url == "https://ntfy.example/naip"
    assert NtfyChannel("https://ntfy.example", topic="ops").url == "https://ntfy.example/ops"
    assert NtfyChannel(base_url="https://ntfy.example", topic="ops").url == "https://ntfy.example/ops"
    with pytest.raises(ValueError):
        NtfyChannel()
    with pytest.raises(ValueError):
        NtfyChannel("ftp://ntfy.example/naip")


@pytest.mark.parametrize(("severity", "priority"), [
    (Severity.INFO, "3"),
    (Severity.WARNING, "4"),
    (Severity.CRITICAL, "5"),
])
def test_ntfy_priority_tags_and_auth(monkeypatch: pytest.MonkeyPatch, severity: Severity, priority: str) -> None:
    cap = capture(monkeypatch)
    channel = NtfyChannel("https://ntfy.example/naip", token="tk_test")
    result = channel.send(Alert(key="disk", title="Disk full", message="user-secret-phrase", severity=severity,
                                service="api", tags=("disk",)))
    assert result.ok and result.status_code == 200 and result.channel == "ntfy"
    call = cap.calls[0]
    assert call["method"] == "POST" and call["url"] == "https://ntfy.example/naip"
    assert call["headers"]["Authorization"] == "Bearer tk_test"
    assert call["headers"]["Priority"] == priority
    assert call["headers"]["Title"] == "Disk full"
    assert call["headers"]["Tags"].startswith(channel_tag(severity))
    assert "disk" in call["headers"]["Tags"]
    assert b"user-secret-phrase" not in call["body"]


def channel_tag(severity: Severity) -> str:
    return {Severity.INFO: "information_source", Severity.WARNING: "warning", Severity.CRITICAL: "rotating_light"}[severity]


def test_ntfy_basic_auth_and_message_when_content_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    NtfyChannel("https://ntfy.example/naip", auth=("user", "pw")).send(
        Alert(key="disk", title="Disk full", message="spindle at 90%", severity=Severity.WARNING, content_free=False))
    call = cap.calls[0]
    assert call["headers"]["Authorization"] == "Basic " + base64.b64encode(b"user:pw").decode()
    assert call["body"] == b"spindle at 90%"


def test_ntfy_unicode_title_is_a_latin1_header(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    NtfyChannel("https://ntfy.example/naip").send(Alert(key="k", title="Déjà vu"))
    cap.calls[0]["headers"]["Title"].encode("latin-1")


def test_ntfy_click_and_actions_from_alert_metadata_and_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    track = "https://globe.example/?icao=a835af"
    action = f"view, Track, {track}"
    NtfyChannel("https://ntfy.example/naip").send(
        Alert(key="k", title="Up", content_free=False, metadata={"click": track, "actions": action}))
    assert cap.calls[0]["headers"]["Click"] == track
    assert cap.calls[0]["headers"]["Actions"] == action

    NtfyChannel("https://ntfy.example/naip", click="https://status.example",
                actions="view, Status, https://status.example").send(
        Alert(key="k", title="Up", content_free=False))
    assert cap.calls[1]["headers"]["Click"] == "https://status.example"
    assert cap.calls[1]["headers"]["Actions"] == "view, Status, https://status.example"

    NtfyChannel("https://ntfy.example/naip", click="https://status.example").send(
        Alert(key="k", title="Up", click=track, actions=action, content_free=False))
    assert cap.calls[2]["headers"]["Click"] == track
    assert cap.calls[2]["headers"]["Actions"] == action


def test_ntfy_click_and_actions_are_omitted_when_content_free(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    channel = NtfyChannel("https://ntfy.example/naip", click="https://status.example",
                          actions="view, Status, https://status.example")
    channel.send(Alert(key="disk", title="Disk full", message="user-secret-phrase",
                       click="https://leak.example", actions="view, Leak, https://leak.example",
                       metadata={"click": "https://meta.example", "actions": "view, Meta, https://meta.example"}))
    headers = cap.calls[0]["headers"]
    assert "Click" not in headers and "Actions" not in headers
    assert b"user-secret-phrase" not in cap.calls[0]["body"]

    NtfyChannel("https://ntfy.example/naip").send(Alert(key="disk", title="Disk full", content_free=False))
    assert "Click" not in cap.calls[1]["headers"] and "Actions" not in cap.calls[1]["headers"]

    NtfyChannel("https://ntfy.example/naip").send(
        Alert(key="disk", title="Disk full", content_free=False, metadata={"click": 1, "actions": ""}))
    assert "Click" not in cap.calls[2]["headers"] and "Actions" not in cap.calls[2]["headers"]


def test_ntfy_click_rejects_a_non_string_and_crlf() -> None:
    with pytest.raises(TypeError, match="click"):
        Alert(key="k", title="T", click=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="CR or LF"):
        Alert(key="k", title="T", click="https://status.example\nX-Injected: 1")
    with pytest.raises(ValueError, match="CR or LF"):
        Alert(key="k", title="T", actions="view, Track, https://x.example\r\nX-Injected: 1")
    with pytest.raises(ValueError, match="CR or LF"):
        NtfyChannel("https://ntfy.example/naip", click="https://status.example\nX-Injected: 1")


def test_ntfy_metadata_click_rejects_crlf(monkeypatch: pytest.MonkeyPatch) -> None:
    capture(monkeypatch)
    with pytest.raises(ValueError, match="CR or LF"):
        NtfyChannel("https://ntfy.example/naip").send(
            Alert(key="k", title="T", content_free=False,
                  metadata={"click": "https://status.example\nX-Injected: 1"}))


def test_ntfy_auth_headers_and_post(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    bearer = NtfyChannel("https://ntfy.example/naip", token="tk_test")
    assert bearer.auth_headers() == {"Authorization": "Bearer tk_test"}
    basic = NtfyChannel("https://ntfy.example/naip", auth=("user", "pw"))
    assert basic.auth_headers()["Authorization"] == "Basic " + base64.b64encode(b"user:pw").decode()
    assert NtfyChannel("https://ntfy.example/naip").auth_headers() == {}
    result = bearer.post(b"hi", {"Title": "T", "Click": "https://status.example"})
    assert result.ok
    assert cap.calls[0]["headers"]["Authorization"] == "Bearer tk_test"
    assert cap.calls[0]["headers"]["Click"] == "https://status.example"
    assert cap.calls[0]["body"] == b"hi"


def test_ntfy_http_and_network_failures_do_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch, status=401)
    result = NtfyChannel("https://ntfy.example/naip").send(Alert(key="k", title="T"))
    assert not result.ok and result.status_code == 401 and result.detail == "HTTP 401"

    capture(monkeypatch, error=HttpError("timed out"))
    failed = NtfyChannel("https://ntfy.example/naip").send(Alert(key="k", title="T"))
    assert not failed.ok and failed.detail == "timed out" and cap.calls  # cap was replaced; failed returned


def test_ntfy_channel_reaches_urllib(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Resp:
        status = 200

        def read(self, _n: int = -1) -> bytes:
            return b"{}"

        def __enter__(self):
            return self

        def __exit__(self, *_a: object) -> bool:
            return False

    def urlopen(req: urllib.request.Request, timeout: float = 0):
        seen["url"] = req.full_url
        seen["priority"] = req.get_header("Priority")
        seen["body"] = req.data
        seen["auth"] = req.get_header("Authorization")
        return Resp()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    result = NtfyChannel("https://ntfy.example/naip", token="tk").send(
        Alert(key="disk", title="Disk full", message="user-secret-phrase", severity=Severity.WARNING, service="api"))
    assert result.ok and result.status_code == 200
    assert seen["url"] == "https://ntfy.example/naip"
    assert seen["priority"] == "4" and seen["auth"] == "Bearer tk"
    assert b"user-secret-phrase" not in seen["body"]


def test_slack_blocks_omit_message_until_content_is_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    cap = capture(monkeypatch)
    url = "https://hooks.slack.com/services/T00/B00/secret"
    channel = SlackWebhookChannel(url)
    assert "secret" not in repr(channel)
    channel.send(Alert(key="disk", title="Disk full", message="user-secret-phrase", severity=Severity.CRITICAL,
                       service="api", tags=("disk",)))
    payload = json.loads(cap.calls[0]["body"])
    assert cap.calls[0]["url"] == url
    assert cap.calls[0]["headers"]["Content-Type"] == "application/json"
    assert payload["blocks"][0]["text"]["text"] == "Disk full"
    assert "disk" in payload["blocks"][1]["elements"][0]["text"]
    assert "user-secret-phrase" not in cap.calls[0]["body"].decode()
    assert len(payload["blocks"]) == 2

    channel.send(Alert(key="disk", title="Disk full", message="<@channel> & co", severity=Severity.WARNING,
                       content_free=False))
    body = cap.calls[1]["body"].decode()
    assert "&lt;@channel&gt;" in body and "&amp;" in body
    assert "<@channel>" not in body


def test_slack_failure_does_not_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    capture(monkeypatch, error=HttpError("connection refused"))
    result = SlackWebhookChannel("https://hooks.slack.com/services/T/B/x").send(Alert(key="k", title="T"))
    assert not result.ok and result.detail == "connection refused"
    with pytest.raises(ValueError):
        SlackWebhookChannel("not-a-url")


def test_composite_isolates_a_failing_channel() -> None:
    class Boom:
        name = "boom"

        def send(self, alert: Alert) -> None:
            raise RuntimeError("user-secret-phrase")

    memory = MemoryChannel()
    result = CompositeChannel([Boom(), memory]).send(
        Alert(key="k", title="Hello", message="user-secret-phrase", content_free=False))
    assert memory.sent[0].title == "Hello"
    assert not result.ok and result.detail == "failed: boom"
    assert result.results[0].ok is False and result.results[0].detail == "RuntimeError"
    assert "user-secret-phrase" not in result.results[0].detail
    assert result.results[1].ok is True


def test_console_skips_the_message_when_content_free() -> None:
    buf = io.StringIO()
    ConsoleChannel(buf).send(Alert(key="disk", title="Disk full", message="user-secret-phrase", service="api",
                                   severity=Severity.WARNING))
    assert "Disk full" in buf.getvalue() and "user-secret-phrase" not in buf.getvalue()
    ConsoleChannel(buf).send(Alert(key="disk", title="Disk full", message="spindle", content_free=False))
    assert "spindle" in buf.getvalue()


def test_memory_and_async_send() -> None:
    import asyncio

    memory = MemoryChannel("inbox")
    alert = Alert(key="k", title="T")
    assert asyncio.run(memory.send_async(alert)).ok
    assert memory.sent == [alert]
