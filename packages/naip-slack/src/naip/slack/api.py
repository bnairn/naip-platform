"""The Slack Web API, as far as this package needs it: one JSON POST per method.

`SlackApiError` carries the method and a short code, never a response body, so it is safe to log or print.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Protocol

_CODE_RE = re.compile(r"[a-z0-9_]{1,64}")
_METHOD_RE = re.compile(r"[A-Za-z0-9_.]{1,64}")


class SlackApiError(Exception):
    """A failed Slack call. `str()` is "<method>: <code>" and nothing else.

    `code` is Slack's `error` code when it is a short code ([a-z0-9_]{1,64}), "http_<status>" for an HTTP error,
    "timeout", or "unknown"."""

    def __init__(self, method: str, code: str) -> None:
        self.method = method if isinstance(method, str) and _METHOD_RE.fullmatch(method) else "unknown"
        self.code = code if isinstance(code, str) and _CODE_RE.fullmatch(code) else "unknown"
        super().__init__(f"{self.method}: {self.code}")


class SlackApi(Protocol):
    def call(self, method: str, payload: dict, *, timeout: float | None = None) -> dict:
        """Call a Web API method. Raises SlackApiError. `timeout=None` means the client's default."""
        ...


class WebApi:
    """A SlackApi over urllib with a bot token. `timeout` is the default for calls that don't pass one.

    urllib applies a timeout to each socket operation (connect, each read), not to the call as a whole."""

    def __init__(self, token: str, *, timeout: float = 10.0, base_url: str = "https://slack.com/api/") -> None:
        if not isinstance(token, str) or not token.strip():
            raise ValueError("Slack token is blank")
        self._token = token
        self.timeout = timeout
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"

    def __repr__(self) -> str:
        return f"WebApi(timeout={self.timeout!r})"

    def call(self, method: str, payload: dict, *, timeout: float | None = None) -> dict:
        request = urllib.request.Request(
            self.base_url + method, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {self._token}"})
        code: str | None = None
        data: object = None
        # Build the error outside the except blocks, so it carries no __context__ with a response body.
        try:
            with urllib.request.urlopen(request, timeout=self.timeout if timeout is None else timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            code = f"http_{e.code}"
        except TimeoutError:
            code = "timeout"
        except urllib.error.URLError as e:
            code = "timeout" if isinstance(e.reason, TimeoutError) else "unknown"
        except (OSError, ValueError):
            code = "unknown"
        if code is not None:
            raise SlackApiError(method, code) from None
        if not isinstance(data, dict):
            raise SlackApiError(method, "unknown") from None
        if not data.get("ok"):
            error = data.get("error")
            raise SlackApiError(method, error if isinstance(error, str) else "unknown") from None
        return data
