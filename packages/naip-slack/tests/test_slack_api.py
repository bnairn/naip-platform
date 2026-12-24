from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest

from naip.slack import SlackApiError, WebApi

SENTINEL = "SENTINEL-7f3a"


class _Handler(BaseHTTPRequestHandler):
    responses: ClassVar[dict[str, tuple[int, bytes]]] = {}
    seen: ClassVar[list[tuple[str, str, dict]]] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length))
        self.seen.append((self.path, self.headers.get("Authorization", ""), body))
        status, raw = self.responses.get(self.path, (200, b'{"ok": true}'))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def server():
    _Handler.responses, _Handler.seen = {}, []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/api", _Handler
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_call_posts_json_with_the_token(server) -> None:
    url, handler = server
    api = WebApi("xoxb-fake", base_url=url)
    assert api.call("chat.update", {"channel": "C1"}) == {"ok": True}
    assert handler.seen == [("/api/chat.update", "Bearer xoxb-fake", {"channel": "C1"})]


def test_slack_errors_carry_the_method_and_a_short_code_only(server) -> None:
    url, handler = server
    api = WebApi("xoxb-fake", base_url=url + "/")
    handler.responses["/api/chat.update"] = (200, json.dumps({"ok": False, "error": "channel_not_found",
                                                               "detail": SENTINEL}).encode())
    handler.responses["/api/views.open"] = (200, json.dumps({"ok": False, "error": f"bad {SENTINEL}"}).encode())
    handler.responses["/api/auth.test"] = (500, SENTINEL.encode())
    handler.responses["/api/bad.json"] = (200, SENTINEL.encode())
    handler.responses["/api/list.json"] = (200, b"[1]")
    expected = {"chat.update": "channel_not_found", "views.open": "unknown", "auth.test": "http_500",
                "bad.json": "unknown", "list.json": "unknown"}
    for method, code in expected.items():
        with pytest.raises(SlackApiError) as info:
            api.call(method, {})
        assert str(info.value) == f"{method}: {code}"
        assert info.value.__cause__ is None and info.value.__context__ is None
        assert info.value.__suppress_context__


def test_slack_api_error_sanitises_what_it_is_given() -> None:
    assert str(SlackApiError("chat.update", f"{{'error': '{SENTINEL}'}}")) == "chat.update: unknown"
    assert str(SlackApiError(f"x {SENTINEL}", "x" * 65)) == "unknown: unknown"
    assert str(SlackApiError("chat.update", "http_404")) == "chat.update: http_404"


def test_the_timeout_reaches_urlopen() -> None:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)   # accepts the connection (backlog) and never answers
    try:
        api = WebApi("xoxb-fake", base_url=f"http://127.0.0.1:{listener.getsockname()[1]}/api/")
        started = time.monotonic()
        with pytest.raises(SlackApiError) as info:
            api.call("views.open", {}, timeout=0.2)
        elapsed = time.monotonic() - started
        assert str(info.value) == "views.open: timeout"
        assert 0.15 < elapsed < 3.0
    finally:
        listener.close()


def test_connection_refused_is_unknown() -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    with pytest.raises(SlackApiError) as info:
        WebApi("xoxb-fake", base_url=f"http://127.0.0.1:{port}/api/").call("chat.update", {}, timeout=1)
    assert str(info.value) == "chat.update: unknown"


def test_repr_hides_the_token_and_a_blank_token_raises() -> None:
    api = WebApi("xoxb-fake", timeout=7.0)
    assert "xoxb-fake" not in repr(api) and "7.0" in repr(api)
    with pytest.raises(ValueError):
        WebApi(" ")
