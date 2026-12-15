import asyncio
import json
import logging
import re

from naip.obs import asgi, current_request_id
from naip.obs.logs import JsonFormatter


def test_request_event_uses_route_template_and_status(monkeypatch):
    seen = []
    monkeypatch.setattr(asgi, "record_request", lambda *a, **k: seen.append(a))

    class Route:
        path = "/items/{item_id}"

    async def app(scope, receive, send):
        scope["route"] = Route()
        await send({"type": "http.response.start", "status": 404})

    async def send(message):
        pass

    mw = asgi.RequestEvents(app)
    asyncio.run(mw({"type": "http", "path": "/items/secret-42", "method": "GET"}, None, send))
    assert seen[0][:3] == ("/items/{item_id}", "GET", 404)

    async def bare(scope, receive, send):
        await send({"type": "http.response.start", "status": 200})

    asyncio.run(asgi.RequestEvents(bare, known_paths={"/ping"})({"type": "http", "path": "/ping", "method": "GET"},
                                                                  None, send))
    asyncio.run(asgi.RequestEvents(bare)({"type": "http", "path": "/u/bob", "method": "GET"}, None, send))
    assert [s[0] for s in seen[1:]] == ["/ping", "other"]


def _run(monkeypatch, headers=(), app_headers=()):
    """One request through RequestEvents; returns (event request_id, id seen in the app, log line, response headers)."""
    events, inside, sent = [], {}, []
    monkeypatch.setattr(asgi, "record_request", lambda *a, **k: events.append(k.get("request_id")))
    formatter = JsonFormatter("svc")

    async def app(scope, receive, send):
        inside["id"] = current_request_id()
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "handled", None, None)
        inside["log"] = json.loads(formatter.format(record))
        await send({"type": "http.response.start", "status": 200, "headers": list(app_headers)})
        await send({"type": "http.response.body", "body": b"ok"})

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/x", "method": "GET", "headers": list(headers)}
    asyncio.run(asgi.RequestEvents(app)(scope, None, send))
    response_headers = sent[0]["headers"]
    assert sent[1] == {"type": "http.response.body", "body": b"ok"}
    return events[0], inside["id"], inside["log"], response_headers


def _header(headers, name=b"x-request-id"):
    values = [v.decode() for k, v in headers if k.lower() == name]
    assert len(values) == 1
    return values[0]


def test_generated_request_id_reaches_event_log_and_header(monkeypatch):
    event_id, app_id, log, headers = _run(monkeypatch, app_headers=[(b"content-type", b"text/plain")])
    assert re.fullmatch(r"[0-9a-f]{32}", event_id)
    assert app_id == event_id == log["request_id"] == _header(headers)
    assert (b"content-type", b"text/plain") in headers
    assert current_request_id() is None  # reset after the request


def test_incoming_request_id_is_propagated(monkeypatch):
    event_id, app_id, log, headers = _run(monkeypatch, headers=[(b"X-Request-ID", b"abc-123.Z_9:x")])
    assert event_id == app_id == log["request_id"] == _header(headers) == "abc-123.Z_9:x"


def test_malformed_request_id_is_replaced(monkeypatch):
    for bad in (b"", b"a" * 129, b"has space", b"bob@example.com", b"x\r\nSet-Cookie: y", "é".encode("latin-1")):
        event_id, app_id, log, headers = _run(monkeypatch, headers=[(b"x-request-id", bad)])
        assert re.fullmatch(r"[0-9a-f]{32}", event_id), bad
        assert app_id == log["request_id"] == _header(headers) == event_id


def test_app_set_request_id_header_is_replaced(monkeypatch):
    event_id, _, _, headers = _run(monkeypatch, headers=[(b"x-request-id", b"client-1")],
                                   app_headers=[(b"X-Request-ID", b"app-chosen")])
    assert _header(headers) == event_id == "client-1"


def test_no_request_id_in_logs_outside_a_request():
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "startup", None, None)
    assert "request_id" not in json.loads(JsonFormatter("svc").format(record))


def test_lifespan_scope_passes_through_untouched():
    seen = []

    async def app(scope, receive, send):
        seen.append(current_request_id())

    asyncio.run(asgi.RequestEvents(app)({"type": "lifespan"}, None, None))
    assert seen == [None]
