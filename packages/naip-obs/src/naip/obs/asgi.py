"""ASGI middleware: one `http` health event per request (route template, method, status, duration).

    from naip.obs.asgi import RequestEvents
    app = RequestEvents(app)                       # FastAPI / Starlette / any ASGI app

The route is the matched template (`/items/{item_id}`), never the concrete path, so IDs and other
personal values stay out of events. Unmatched paths are reported as "other" unless listed in
`known_paths`. Never reads the body.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

from naip.obs.events import record_request


class RequestEvents:
    def __init__(self, app: Any, known_paths: Iterable[str] = ()) -> None:
        self.app, self.known_paths = app, set(known_paths)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        t0, status = time.monotonic(), {"code": 500}

        async def _send(message: dict) -> None:
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status", 500)
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            template = getattr(scope.get("route"), "path", None)
            path = scope.get("path", "")
            route = template or (path if path in self.known_paths else "other")
            try:
                record_request(route, scope.get("method", ""), status["code"], time.monotonic() - t0)
            except Exception:  # noqa: BLE001, S110 - telemetry must never break a request
                pass
