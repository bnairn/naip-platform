"""ASGI middleware: one `http` health event per request (route template, method, status, duration, request id).

    from naip.obs.asgi import RequestEvents
    app = RequestEvents(app)                       # FastAPI / Starlette / any ASGI app

The route is the matched template (`/items/{item_id}`), never the concrete path, so IDs and other
personal values stay out of events. Unmatched paths are reported as "other" unless listed in
`known_paths`. Never reads the body.

Each request gets a correlation id: the request's `X-Request-ID` header when it is well-formed (1-128
characters from `A-Z a-z 0-9 . _ : -`), otherwise a new uuid4 hex. It is the `request_id` of the `http`
event and of every JSON log record written during the request (`current_request_id()`), and is echoed
in the response's `X-Request-ID` header.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Iterable
from contextvars import ContextVar
from typing import Any

from naip.obs.events import record_request

HEADER = b"x-request-id"
_VALID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
_request_id: ContextVar[str | None] = ContextVar("naip_obs_request_id", default=None)


def current_request_id() -> str | None:
    """The correlation id of the request being handled, or None outside a `RequestEvents` request."""
    return _request_id.get()


def _request_id_from(scope: dict) -> str:
    for name, value in scope.get("headers") or ():
        if bytes(name).lower() == HEADER:
            candidate = bytes(value).decode("latin-1")
            if _VALID.fullmatch(candidate):
                return candidate
            break
    return uuid.uuid4().hex


class RequestEvents:
    def __init__(self, app: Any, known_paths: Iterable[str] = ()) -> None:
        self.app, self.known_paths = app, set(known_paths)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        t0, status = time.monotonic(), {"code": 500}
        request_id = _request_id_from(scope)
        token = _request_id.set(request_id)

        async def _send(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status", 500)
                headers = [(k, v) for k, v in message.get("headers") or () if bytes(k).lower() != HEADER]
                message = {**message, "headers": [*headers, (HEADER, request_id.encode("latin-1"))]}
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            template = getattr(scope.get("route"), "path", None)
            path = scope.get("path", "")
            route = template or (path if path in self.known_paths else "other")
            try:
                record_request(route, scope.get("method", ""), status["code"], time.monotonic() - t0,
                               request_id=request_id)
            except Exception:  # noqa: BLE001, S110 - telemetry must never break a request
                pass
            _request_id.reset(token)
