"""Delivery channels. Sync ``send`` is the core; ``send_async`` runs it on a worker thread.

A channel returns a ``DeliveryResult`` and does not raise for HTTP failures. ``CompositeChannel``
keeps going when one child raises, so one bad webhook cannot drop the others.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections.abc import Mapping, Sequence
from email.header import Header
from typing import Any, Protocol, TextIO, runtime_checkable
from urllib.parse import urlparse

from naip.alerts import _http
from naip.alerts.model import Alert, DeliveryResult, Severity

_NTFY_PRIORITY = {Severity.INFO: "3", Severity.WARNING: "4", Severity.CRITICAL: "5"}
_NTFY_TAG = {Severity.INFO: "information_source", Severity.WARNING: "warning", Severity.CRITICAL: "rotating_light"}


def _http_url(url: str) -> str:
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("channel URL must be http(s)")
    return cleaned


def _join(base: str, topic: str) -> str:
    return base.rstrip("/") + "/" + topic.strip().lstrip("/")


def ntfy_url(url: str | None = None, *, topic: str | None = None, base_url: str | None = None) -> str:
    """A full topic URL, or a server base plus a topic (``https://ntfy.sh`` + ``naip``)."""
    if url and topic:
        return _http_url(_join(url, topic))
    if url:
        return _http_url(url)
    if base_url and topic:
        return _http_url(_join(base_url, topic))
    raise ValueError("NtfyChannel needs a topic URL, or a base URL and a topic")


def _header(value: str, limit: int) -> str:
    text = value[:limit]
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        return Header(text, "utf-8").encode()
    return text


def _ntfy_tags(alert: Alert) -> str:
    seen: list[str] = []
    for tag in (_NTFY_TAG[alert.severity], *alert.tags):
        cleaned = str(tag).strip().replace(",", "_")
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    return ",".join(seen)


def _header_value(value: Any, name: str) -> str | None:
    """A stripped header value, or None when unset. CR/LF is rejected."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF")
    cleaned = value.strip()
    return cleaned or None


def _ntfy_meta(alert: Alert, name: str) -> str | None:
    """``click`` / ``actions`` from the alert field, else from ``wire_metadata``.

    Content-free alerts send neither: ``wire_metadata`` is empty, and the fields are withheld too.
    """
    if alert.content_free:
        return None
    field = getattr(alert, name)
    if field:
        return field
    raw = alert.wire_metadata.get(name)
    if not isinstance(raw, str):
        return None
    return _header_value(raw, name)


def _safe_detail(exc: BaseException) -> str:
    """Exception class only. The message might quote alert text."""
    return type(exc).__name__


class _AsyncSend:
    name: str

    def send(self, alert: Alert) -> DeliveryResult:
        raise NotImplementedError

    async def send_async(self, alert: Alert) -> DeliveryResult:
        return await asyncio.to_thread(self.send, alert)


@runtime_checkable
class Channel(Protocol):
    """Anything with ``name`` and ``send(alert)`` can be handed to ``AlertManager``."""

    name: str

    def send(self, alert: Alert) -> DeliveryResult: ...


class NtfyChannel(_AsyncSend):
    """Publish to ntfy. ``url`` may already include the topic, or pass ``base_url`` and ``topic``.

    Priority header: INFO 3, WARNING 4, CRITICAL 5. ``token`` is a bearer token; ``auth`` is
    ``(user, password)`` basic auth. The notification body is the message only when the alert is
    not content-free. ``click`` is the ntfy Click URL; ``actions`` is the ntfy Actions header.
    Per-alert values override these defaults. Content-free alerts send neither header, from any
    source (fields, metadata, or these defaults).
    """

    name = "ntfy"

    def __init__(self, url: str | None = None, *, topic: str | None = None, base_url: str | None = None,
                 token: str | None = None, auth: tuple[str, str] | None = None, timeout: float = 10.0,
                 click: str | None = None, actions: str | None = None) -> None:
        self.url = ntfy_url(url, topic=topic, base_url=base_url)
        self.token = token.strip() if isinstance(token, str) and token.strip() else None
        self._auth = auth
        self.timeout = timeout
        self.click = _header_value(click, "click")
        self.actions = _header_value(actions, "actions")

    def __repr__(self) -> str:
        authed = "yes" if self.token or self._auth else "no"
        return f"NtfyChannel(url={self.url!r}, auth={authed})"

    def auth_headers(self) -> dict[str, str]:
        """Authorization header for this channel, or empty. Public so a subclass need not read ``_auth``."""
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        if self._auth:
            user, password = self._auth
            raw = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
            return {"Authorization": f"Basic {raw}"}
        return {}

    def post(self, body: bytes, headers: Mapping[str, str] | None = None) -> DeliveryResult:
        """POST ``body`` to the topic with ``headers`` plus this channel's auth. Does not raise for HTTP errors."""
        merged = dict(headers or {})
        merged.update(self.auth_headers())
        try:
            resp = _http.request("POST", self.url, body=body, headers=merged, timeout=self.timeout)
        except _http.HttpError as exc:
            return DeliveryResult(channel=self.name, ok=False, detail=str(exc))
        if resp.status >= 400:
            return DeliveryResult(channel=self.name, ok=False, status_code=resp.status, detail=f"HTTP {resp.status}")
        return DeliveryResult(channel=self.name, ok=True, status_code=resp.status)

    def send(self, alert: Alert) -> DeliveryResult:
        headers = {"Title": _header(alert.title, 250), "Priority": _NTFY_PRIORITY[alert.severity],
                   "Tags": _ntfy_tags(alert)}
        if not alert.content_free:
            click = _ntfy_meta(alert, "click") or self.click
            if click:
                headers["Click"] = _header(click, 2048)
            actions = _ntfy_meta(alert, "actions") or self.actions
            if actions:
                headers["Actions"] = _header(actions, 4096)
        if alert.content_free:
            text = " ".join(part for part in (alert.severity.value, alert.service or "", alert.key) if part)
        else:
            text = alert.wire_message or alert.title
        return self.post(text.encode("utf-8"), headers)


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class SlackWebhookChannel(_AsyncSend):
    """Slack incoming webhook: a short text fallback plus a header, context line, and optional section."""

    name = "slack"

    def __init__(self, url: str, *, timeout: float = 10.0) -> None:
        self.url = _http_url(url)
        self.timeout = timeout

    def __repr__(self) -> str:
        return "SlackWebhookChannel(url='https://hooks.slack.com/...')"

    def _payload(self, alert: Alert) -> dict:
        sev = alert.severity.value.upper()
        service = alert.service or "naip"
        headline = f"[{sev}] {service}: {alert.title}"
        context = f"*{_slack_escape(sev)}* · {_slack_escape(service)} · `{_slack_escape(alert.key)}`"
        if alert.tags:
            context += " · " + " ".join(f"`{_slack_escape(tag)}`" for tag in alert.tags)
        header = alert.title.replace("\n", " ")[:150]
        blocks: list[dict] = [
            {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": context}]},
        ]
        text = _slack_escape(headline)
        if alert.wire_message:
            shown = _slack_escape(alert.wire_message)[:3000]
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": shown}})
            text = text + "\n" + shown
        return {"text": text, "blocks": blocks}

    def send(self, alert: Alert) -> DeliveryResult:
        body = json.dumps(self._payload(alert)).encode("utf-8")
        try:
            resp = _http.request("POST", self.url, body=body, headers={"Content-Type": "application/json"},
                                 timeout=self.timeout)
        except _http.HttpError as exc:
            return DeliveryResult(channel=self.name, ok=False, detail=str(exc))
        if resp.status >= 400:
            return DeliveryResult(channel=self.name, ok=False, status_code=resp.status, detail=f"HTTP {resp.status}")
        return DeliveryResult(channel=self.name, ok=True, status_code=resp.status)


class MemoryChannel(_AsyncSend):
    """Keeps delivered alerts in process. For tests and for a manager with nowhere else to send."""

    def __init__(self, name: str = "memory") -> None:
        self.name = name
        self.sent: list[Alert] = []

    def send(self, alert: Alert) -> DeliveryResult:
        self.sent.append(alert)
        return DeliveryResult(channel=self.name, ok=True)


class ConsoleChannel(_AsyncSend):
    """One line on stderr (or ``stream``). The message is included only when the alert allows it."""

    name = "console"

    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream if stream is not None else sys.stderr

    def send(self, alert: Alert) -> DeliveryResult:
        service = alert.service or "-"
        line = f"[{alert.severity.value.upper()}] {service} {alert.key}: {alert.title}"
        if alert.wire_message:
            line = line + "\n" + alert.wire_message
        print(line, file=self.stream)
        return DeliveryResult(channel=self.name, ok=True)


class CompositeChannel(_AsyncSend):
    """Fan-out. A child that raises or returns a failed result does not stop the rest."""

    def __init__(self, channels: Sequence[Channel], name: str = "composite") -> None:
        self.channels = list(channels)
        self.name = name

    def send(self, alert: Alert) -> DeliveryResult:
        results: list[DeliveryResult] = []
        for channel in self.channels:
            try:
                result = channel.send(alert)
            except Exception as exc:  # noqa: BLE001 - one child must not drop the others
                result = DeliveryResult(channel=getattr(channel, "name", "channel"), ok=False, detail=_safe_detail(exc))
            if not isinstance(result, DeliveryResult):
                result = DeliveryResult(channel=getattr(channel, "name", "channel"), ok=False, detail="bad result")
            results.append(result)
        ok = all(item.ok for item in results) if results else True
        failed = [item.channel for item in results if not item.ok]
        detail = "" if not failed else "failed: " + ", ".join(failed)
        return DeliveryResult(channel=self.name, ok=ok, detail=detail, results=tuple(results))
