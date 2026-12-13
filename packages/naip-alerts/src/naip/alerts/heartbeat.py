"""Dead-man's-switch heartbeats. A dead endpoint logs a warning and returns; it does not fail the job.

Healthchecks.io (including a self-hosted ping URL whose path ends in a UUID): ``GET /<uuid>``,
``GET /<uuid>/start``, ``POST /<uuid>/fail``. Better Stack: ``GET`` the heartbeat URL, ``POST``
``/fail``; there is no start signal, so ``ping_start`` is a skipped success and does not look like
a healthy ping. Anything else is a generic webhook: ``POST {"status": "start"|"ok"|"fail"}``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import types
from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from typing import Any, Self
from urllib.parse import urlparse

from naip.alerts import _http

log = logging.getLogger("naip.alerts")

_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_KINDS = ("healthchecks", "betterstack", "generic")


def classify_heartbeat(url: str) -> str:
    parsed = urlparse(_base_url(url))
    host = parsed.netloc.lower()
    if "betterstack.com" in host or "betteruptime.com" in host:
        return "betterstack"
    if host.endswith("hc-ping.com") or "healthchecks.io" in host:
        return "healthchecks"
    tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if _UUID_RE.fullmatch(tail):
        return "healthchecks"
    return "generic"


def _base_url(url: str) -> str:
    trimmed = url.rstrip("/")
    for suffix in ("/start", "/fail"):
        if trimmed.endswith(suffix):
            trimmed = trimmed[: -len(suffix)]
            break
    return trimmed


def _join(base: str, suffix: str) -> str:
    return base.rstrip("/") + "/" + suffix


@dataclass(frozen=True)
class HeartbeatResult:
    ok: bool
    action: str
    status_code: int | None = None
    detail: str = ""
    skipped: bool = False


class _Track:
    """``with client.track()`` / ``async with`` and the callable used by ``@client.track()``."""

    def __init__(self, client: HeartbeatClient) -> None:
        self.client = client
        self.start: HeartbeatResult | None = None
        self.outcome: HeartbeatResult | None = None

    def __enter__(self) -> Self:
        self.start = self.client.ping_start()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 tb: types.TracebackType | None) -> bool:
        try:
            if exc_type is None:
                self.outcome = self.client.ping_ok()
            else:
                self.outcome = self.client.ping_fail(exc)
        except Exception:  # noqa: BLE001 - a heartbeat bug must not replace the job's exception
            log.warning("naip.alerts heartbeat track failed")
            self.outcome = HeartbeatResult(ok=False, action="fail" if exc_type else "ok", detail="track failed")
        return False

    async def __aenter__(self) -> Self:
        self.start = await self.client.ping_start_async()
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                        tb: types.TracebackType | None) -> bool:
        try:
            if exc_type is None:
                self.outcome = await self.client.ping_ok_async()
            else:
                self.outcome = await self.client.ping_fail_async(exc)
        except Exception:  # noqa: BLE001 - a heartbeat bug must not replace the job's exception
            log.warning("naip.alerts heartbeat track failed")
            self.outcome = HeartbeatResult(ok=False, action="fail" if exc_type else "ok", detail="track failed")
        return False

    def __call__(self, func: Callable) -> Callable:
        return self.client._decorate(func)


class HeartbeatClient:
    def __init__(self, url: str | None = None, *, kind: str | None = None, timeout: float = 10.0) -> None:
        cleaned = url.strip() if isinstance(url, str) else ""
        if cleaned:
            parsed = urlparse(cleaned)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError("heartbeat URL must be http(s)")
        self.url = cleaned or None
        chosen = (kind or (classify_heartbeat(self.url) if self.url else "generic")).lower()
        if chosen not in _KINDS:
            raise ValueError(f"heartbeat kind must be {', '.join(_KINDS)}, not {kind!r}")
        self.kind = chosen
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"HeartbeatClient(kind={self.kind!r}, configured={self.url is not None})"

    @classmethod
    def from_env(cls, *, timeout: float = 10.0) -> HeartbeatClient:
        """``NAIP_HEARTBEAT_URL``. Unset is a no-op that still returns ok results."""
        url = os.environ.get("NAIP_HEARTBEAT_URL", "").strip()
        return cls(url or None, timeout=timeout)

    def track(self, func: Callable | None = None) -> Any:
        """Context manager, ``@track`` / ``@track()`` decorator. Pings start, then ok or fail.

        The job's exception is re-raised. A heartbeat that cannot be reached is not an exception.
        """
        if func is not None and callable(func):
            return self._decorate(func)
        return _Track(self)

    def _decorate(self, func: Callable) -> Callable:
        if inspect.iscoroutinefunction(func):

            @wraps(func)
            async def async_wrapped(*args: Any, **kwargs: Any) -> Any:
                async with self.track():
                    return await func(*args, **kwargs)

            return async_wrapped

        @wraps(func)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            with self.track():
                return func(*args, **kwargs)

        return wrapped

    def ping_start(self) -> HeartbeatResult:
        if self.kind == "betterstack":
            # A success ping here would make a hung job look healthy.
            return self._skipped("start")
        return self._ping("start")

    def ping_ok(self) -> HeartbeatResult:
        return self._ping("ok")

    def ping_fail(self, error: BaseException | str | None = None) -> HeartbeatResult:
        return self._ping("fail", error)

    async def ping_start_async(self) -> HeartbeatResult:
        return await asyncio.to_thread(self.ping_start)

    async def ping_ok_async(self) -> HeartbeatResult:
        return await asyncio.to_thread(self.ping_ok)

    async def ping_fail_async(self, error: BaseException | str | None = None) -> HeartbeatResult:
        return await asyncio.to_thread(self.ping_fail, error)

    def _skipped(self, action: str, detail: str = "") -> HeartbeatResult:
        if self.url is None and not detail:
            detail = "unset"
        elif not detail:
            detail = "no start signal"
        return HeartbeatResult(ok=True, action=action, detail=detail, skipped=True)

    def _ping(self, action: str, error: BaseException | str | None = None) -> HeartbeatResult:
        if not self.url:
            return self._skipped(action, "unset")
        method, url, body, headers = self._request_parts(action, error)
        try:
            resp = _http.request(method, url, body=body, headers=headers, timeout=self.timeout)
        except _http.HttpError as exc:
            log.warning("naip.alerts heartbeat %s failed: %s", action, exc)
            return HeartbeatResult(ok=False, action=action, detail=str(exc))
        except Exception as exc:  # noqa: BLE001 - a dead endpoint must not fail the job
            log.warning("naip.alerts heartbeat %s failed: %s", action, type(exc).__name__)
            return HeartbeatResult(ok=False, action=action, detail=type(exc).__name__)
        if resp.status >= 400:
            log.warning("naip.alerts heartbeat %s failed: HTTP %s", action, resp.status)
            return HeartbeatResult(ok=False, action=action, status_code=resp.status, detail=f"HTTP {resp.status}")
        return HeartbeatResult(ok=True, action=action, status_code=resp.status)

    def _request_parts(self, action: str, error: BaseException | str | None) -> tuple[str, str, bytes | None, dict[str, str]]:
        assert self.url is not None
        base = _base_url(self.url)
        if self.kind == "generic":
            payload: dict[str, str] = {"status": "ok" if action == "ok" else action}
            if action == "fail":
                payload["error"] = _error_text(error)
            return "POST", base, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"}
        if action == "fail":
            text = _error_text(error).encode("utf-8")
            return "POST", _join(base, "fail"), text, {"Content-Type": "text/plain; charset=utf-8"}
        if action == "start":
            return "GET", _join(base, "start"), None, {}
        return "GET", base, None, {}


def _error_text(error: BaseException | str | None) -> str:
    if error is None:
        return ""
    if isinstance(error, BaseException):
        text = f"{type(error).__name__}: {error}"
    else:
        text = str(error)
    return text[:500]
