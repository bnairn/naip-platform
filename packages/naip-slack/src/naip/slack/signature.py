"""Slack's request signature (https://api.slack.com/authentication/verifying-requests-from-slack).

    verify_request(signing_secret, headers, body)   # True only for a fresh request Slack signed

The check reads two headers and the raw body. It never parses the body, so callers run it before anything else.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from collections.abc import Mapping

_TIMESTAMP_RE = re.compile(r"[0-9]{1,15}")


def check_secret(signing_secret: str) -> None:
    """Raise ValueError for a missing, blank or whitespace signing secret: an empty key would sign anything."""
    if not isinstance(signing_secret, str) or not signing_secret.strip():
        raise ValueError("Slack signing secret is blank")


def lower_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items()}


def verify_request(signing_secret: str, headers: Mapping[str, str], body: bytes, *,
                   now: float | None = None, max_age_s: int = 300) -> bool:
    """True when `x-slack-signature` is `v0=` + HMAC-SHA256(secret, `v0:<timestamp>:<body>`) and
    `x-slack-request-timestamp` is an integer within `max_age_s` of `now`, in either direction.

    Header names are matched case-insensitively. A blank signing secret raises ValueError."""
    check_secret(signing_secret)
    h = lower_headers(headers)
    timestamp = h.get("x-slack-request-timestamp", "").strip()
    signature = h.get("x-slack-signature", "").strip()
    if not signature or not _TIMESTAMP_RE.fullmatch(timestamp):
        return False
    current = time.time() if now is None else now
    if abs(current - int(timestamp)) > max_age_s:
        return False
    base = b"v0:" + timestamp.encode("ascii") + b":" + bytes(body)
    expected = "v0=" + hmac.new(signing_secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), signature.encode("utf-8", "replace"))
