"""Alert payloads and the records left behind after a send attempt.

Dataclasses, same as ``naip.cost.Entry`` and ``naip.evals`` reports: no runtime dependencies, and a
history file is plain JSON a restarted container can read back.

``content_free`` defaults on. Channels then send the title, severity, service, key and tags, and
history stores no message or metadata. Put counts and ids in the title; leave prompts, model output
and user data out. ``click`` and ``actions`` are ntfy headers, sent only when ``content_free`` is off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @classmethod
    def parse(cls, value: Severity | str) -> Severity:
        if isinstance(value, cls):
            return value
        key = str(value).strip().lower()
        try:
            return cls(key)
        except ValueError:
            raise ValueError(f"severity must be info, warning or critical, not {value!r}") from None


_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}


def severity_rank(value: Severity | str) -> int:
    return _RANK[Severity.parse(value)]


def _delivery_from_dict(item: dict[str, Any]) -> DeliveryResult:
    children = tuple(_delivery_from_dict(child) for child in item.get("results") or ())
    return DeliveryResult(channel=str(item.get("channel") or ""), ok=bool(item.get("ok")),
                          status_code=item.get("status_code"), detail=str(item.get("detail") or ""),
                          results=children)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _tags(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        raise TypeError("tags must be a sequence of strings, not str")
    return tuple(str(tag) for tag in value)


def _optional_header(value: Any, name: str) -> str | None:
    """A single-line ntfy header value, or None when unset. CR/LF is rejected (header injection)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"alert {name} must be a string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"alert {name} must not contain CR or LF")
    cleaned = value.strip()
    return cleaned or None


@dataclass(frozen=True)
class Alert:
    """One page. ``key`` is the dedupe identity; ``title`` is the operational label channels show."""

    key: str
    title: str
    message: str = ""
    severity: Severity = Severity.INFO
    service: str | None = None
    tags: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    content_free: bool = True
    click: str | None = None
    actions: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not self.key.strip():
            raise ValueError("alert key must be a non-empty string")
        if not isinstance(self.title, str) or not self.title.strip():
            raise ValueError("alert title must be a non-empty string")
        object.__setattr__(self, "key", self.key.strip())
        object.__setattr__(self, "title", self.title.strip())
        object.__setattr__(self, "message", "" if self.message is None else str(self.message))
        object.__setattr__(self, "severity", Severity.parse(self.severity))
        object.__setattr__(self, "tags", _tags(self.tags))
        if not isinstance(self.metadata, dict):
            raise TypeError("alert metadata must be a dict")
        object.__setattr__(self, "metadata", dict(self.metadata))
        object.__setattr__(self, "created_at", _aware(self.created_at))
        object.__setattr__(self, "content_free", bool(self.content_free))
        object.__setattr__(self, "click", _optional_header(self.click, "click"))
        object.__setattr__(self, "actions", _optional_header(self.actions, "actions"))

    @property
    def wire_message(self) -> str:
        """Text safe to hand to a channel. Empty when ``content_free`` is set."""
        return "" if self.content_free else self.message

    @property
    def wire_metadata(self) -> dict[str, Any]:
        return {} if self.content_free else dict(self.metadata)


@dataclass(frozen=True)
class DeliveryResult:
    """What one channel (or a fan-out) did. ``results`` holds each child when a composite ran."""

    channel: str
    ok: bool
    status_code: int | None = None
    detail: str = ""
    results: tuple[DeliveryResult, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"channel": self.channel, "ok": self.ok, "status_code": self.status_code,
                                "detail": self.detail}
        if self.results:
            data["results"] = [item.to_dict() for item in self.results]
        return data


@dataclass(frozen=True)
class AlertRecord:
    """One row of alert history. ``message`` and ``metadata`` are empty when the alert was content-free."""

    key: str
    title: str
    message: str
    severity: str
    service: str | None
    tags: tuple[str, ...]
    metadata: dict[str, Any]
    created_at: str
    content_free: bool
    delivered: bool
    suppressed: bool
    reason: str
    suppressed_count: int
    results: tuple[DeliveryResult, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.title, "message": self.message, "severity": self.severity,
                "service": self.service, "tags": list(self.tags), "metadata": self.metadata,
                "created_at": self.created_at, "content_free": self.content_free, "delivered": self.delivered,
                "suppressed": self.suppressed, "reason": self.reason, "suppressed_count": self.suppressed_count,
                "results": [item.to_dict() for item in self.results]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AlertRecord:
        results = tuple(_delivery_from_dict(item) for item in data.get("results") or ())
        return cls(key=str(data["key"]), title=str(data["title"]), message=str(data.get("message") or ""),
                   severity=str(data.get("severity") or Severity.INFO.value), service=data.get("service"),
                   tags=tuple(data.get("tags") or ()), metadata=dict(data.get("metadata") or {}),
                   created_at=str(data["created_at"]), content_free=bool(data.get("content_free", True)),
                   delivered=bool(data.get("delivered")), suppressed=bool(data.get("suppressed")),
                   reason=str(data.get("reason") or ""), suppressed_count=int(data.get("suppressed_count") or 0),
                   results=results)
