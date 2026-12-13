"""stdlib HTTP for channels and heartbeats. Not part of the public API.

Response bodies are discarded. ntfy echoes the message it accepted, and a Slack webhook URL is a
secret, so nothing here logs a URL, a header, or a body.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass

USER_AGENT = "naip-alerts/0.1.0"
_MAX_BYTES = 65536


class HttpError(Exception):
    """The peer was not reached, or the connection failed before an HTTP status."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: str = ""


def request(method: str, url: str, *, body: bytes | None = None, headers: dict[str, str] | None = None,
            timeout: float = 10.0) -> HttpResponse:
    merged = {"User-Agent": USER_AGENT}
    if headers:
        merged.update(headers)
    req = urllib.request.Request(url, data=body, headers=merged, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_MAX_BYTES)
            status = int(getattr(resp, "status", None) or resp.getcode())
            return HttpResponse(status, raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        exc.close()
        return HttpResponse(int(exc.code), "")
    except urllib.error.URLError as exc:
        reason = exc.reason
        text = str(getattr(reason, "strerror", None) or reason)
        raise HttpError(text) from exc
    except OSError as exc:
        raise HttpError(exc.strerror or str(exc)) from exc
