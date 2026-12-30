"""Dedupe, quiet hours, routing, and history in front of the channels.

Cooldown is per alert ``key`` (default 6 hours, overridable per call). Quiet hours drop non-critical
alerts; critical still pages unless ``allow_critical`` is turned off, and still respects cooldown so
a retry loop cannot page every few seconds. History is written for deliveries and suppressions.
Neither a channel failure nor a history failure raises out of ``send``.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from naip.alerts.channels import Channel, ConsoleChannel, NtfyChannel, SlackWebhookChannel
from naip.alerts.history import HistoryStore, InMemoryHistoryStore, JsonlHistoryStore
from naip.alerts.model import Alert, AlertRecord, DeliveryResult, Severity, _aware, severity_rank
from naip.config import env_str, names

log = logging.getLogger("naip.alerts")

_QUIET_RE = re.compile(
    r"^\s*(?P<sh>\d{1,2})(?::(?P<sm>\d{2}))?\s*-\s*(?P<eh>\d{1,2})(?::(?P<em>\d{2}))?\s*$"
)


def _as_timedelta(value: timedelta | float) -> timedelta:
    if isinstance(value, timedelta):
        window = value
    else:
        window = timedelta(seconds=float(value))
    if window < timedelta(0):
        return timedelta(0)
    return window


@dataclass(frozen=True)
class QuietHours:
    """Local hours when non-critical alerts are held.

    ``start_hour`` is inclusive and ``end_hour`` is exclusive, in ``tz``. A window that passes
    midnight (22:00–07:00) wraps. ``start == end`` disables the window. Critical alerts are
    delivered during the window when ``allow_critical`` is set (the default).
    """

    start_hour: int
    end_hour: int
    tz: ZoneInfo | str
    allow_critical: bool = True
    start_minute: int = 0
    end_minute: int = 0

    def __post_init__(self) -> None:
        for name, hour, minute in (("start", self.start_hour, self.start_minute),
                                   ("end", self.end_hour, self.end_minute)):
            if not 0 <= hour <= 23 or not 0 <= minute <= 59:
                raise ValueError(f"quiet hours {name} is out of range")
        object.__setattr__(self, "allow_critical", bool(self.allow_critical))
        object.__setattr__(self, "tz", self.zone)  # resolve now so a bad name fails at construction

    @property
    def zone(self) -> ZoneInfo:
        if isinstance(self.tz, ZoneInfo):
            return self.tz
        try:
            return ZoneInfo(str(self.tz))
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown timezone {self.tz!r}") from exc

    @classmethod
    def parse(cls, spec: str, tz: ZoneInfo | str = "UTC", *, allow_critical: bool = True) -> QuietHours:
        """``22-7`` or ``22:00-07:00``."""
        match = _QUIET_RE.match(spec or "")
        if match is None:
            raise ValueError(f"quiet hours must look like 22-7 or 22:00-07:00, not {spec!r}")
        return cls(int(match.group("sh")), int(match.group("eh")), tz, allow_critical=allow_critical,
                   start_minute=int(match.group("sm") or 0), end_minute=int(match.group("em") or 0))

    def _minutes(self, when: datetime) -> int:
        local = _aware(when).astimezone(self.zone)
        return local.hour * 60 + local.minute

    def contains(self, when: datetime) -> bool:
        start = self.start_hour * 60 + self.start_minute
        end = self.end_hour * 60 + self.end_minute
        if start == end:
            return False
        now = self._minutes(when)
        if start < end:
            return start <= now < end
        return now >= start or now < end

    def suppresses(self, when: datetime, severity: Severity | str) -> bool:
        if not self.contains(when):
            return False
        return not (Severity.parse(severity) is Severity.CRITICAL and self.allow_critical)


@dataclass(frozen=True)
class Route:
    """Send to ``channel`` when the alert is at least ``min_severity`` and, if set, carries a tag."""

    channel: Channel
    min_severity: Severity = Severity.INFO
    tags: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        object.__setattr__(self, "min_severity", Severity.parse(self.min_severity))
        if isinstance(self.tags, str):
            raise TypeError("route tags must be a set of strings, not str")
        object.__setattr__(self, "tags", frozenset(self.tags))

    def accepts(self, alert: Alert) -> bool:
        if severity_rank(alert.severity) < severity_rank(self.min_severity):
            return False
        return not (self.tags and self.tags.isdisjoint(alert.tags))


@dataclass
class _Bucket:
    last_sent: datetime | None = None
    cooldown_suppressed: int = 0
    quiet_suppressed: int = 0

    @property
    def held(self) -> int:
        return self.cooldown_suppressed + self.quiet_suppressed


@dataclass(frozen=True)
class _Decision:
    reason: str
    count: int
    deliver: bool


@dataclass(frozen=True)
class SendResult:
    """The manager's answer: delivered, suppressed, and the history row that was appended."""

    delivered: bool
    suppressed: bool
    reason: str
    suppressed_count: int
    record: AlertRecord
    results: tuple[DeliveryResult, ...] = ()

    @property
    def ok(self) -> bool:
        return self.delivered


def _any_ok(result: DeliveryResult) -> bool:
    if result.results:
        return any(_any_ok(item) for item in result.results)
    return result.ok


def _safe_send(channel: Channel, alert: Alert) -> DeliveryResult:
    name = getattr(channel, "name", "channel")
    try:
        result = channel.send(alert)
    except Exception as exc:  # noqa: BLE001 - a channel bug must not drop the rest of the fan-out
        log.warning("naip.alerts channel %s failed for %s: %s", name, alert.key, type(exc).__name__)
        return DeliveryResult(channel=str(name), ok=False, detail=type(exc).__name__)
    if isinstance(result, DeliveryResult):
        return result
    log.warning("naip.alerts channel %s returned %s for %s", name, type(result).__name__, alert.key)
    return DeliveryResult(channel=str(name), ok=False, detail="bad result")


def _record(alert: Alert, when: datetime, *, delivered: bool, suppressed: bool, reason: str, count: int,
            results: tuple[DeliveryResult, ...]) -> AlertRecord:
    return AlertRecord(
        key=alert.key, title=alert.title, message=alert.wire_message, severity=alert.severity.value,
        service=alert.service, tags=alert.tags, metadata=alert.wire_metadata, created_at=when.isoformat(),
        content_free=alert.content_free, delivered=delivered, suppressed=suppressed, reason=reason,
        suppressed_count=count,         results=results,
    )


class AlertManager:
    """One entry point for apps. ``from_env`` is the two-line setup; ``send`` does the rest."""

    DEFAULT_COOLDOWN = timedelta(hours=6)

    def __init__(self, channels: Sequence[Channel] | None = None, *, routes: Sequence[Route] | None = None,
                 history: HistoryStore | None = None, cooldown: timedelta | float = DEFAULT_COOLDOWN,
                 quiet_hours: QuietHours | None = None, service: str | None = None,
                 clock: Any = None) -> None:
        if channels is not None and routes is not None:
            raise TypeError("pass channels or routes, not both")
        if routes is None:
            self.routes: tuple[Route, ...] = tuple(Route(channel) for channel in (channels or ()))
        else:
            self.routes = tuple(routes)
        self.history: HistoryStore = history if history is not None else InMemoryHistoryStore()
        self.cooldown = _as_timedelta(cooldown)
        self.quiet_hours = quiet_hours
        self.service = service or None
        self._clock = clock or (lambda: datetime.now(UTC))
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def _now(self) -> datetime:
        return _aware(self._clock())

    def _bucket(self, key: str) -> _Bucket:
        cached = self._buckets.get(key)
        if cached is not None:
            return cached
        loaded = self._bucket_from_history(key)
        self._buckets[key] = loaded
        return loaded

    def _bucket_from_history(self, key: str) -> _Bucket:
        last = self.history.recent(limit=1, key=key, suppressed=False)
        if not last:
            return _Bucket()
        sent = _parse_created(last[-1].created_at)
        later = self.history.recent(limit=None, key=key, since=sent)
        cooldown_n = sum(1 for row in later if row.reason == "cooldown")
        quiet_n = sum(1 for row in later if row.reason == "quiet_hours")
        return _Bucket(sent, cooldown_n, quiet_n)

    def _decide(self, alert: Alert, moment: datetime, window: timedelta) -> tuple[_Decision, list[Route]]:
        bucket = self._bucket(alert.key)
        if self.quiet_hours is not None and self.quiet_hours.suppresses(moment, alert.severity):
            bucket.quiet_suppressed += 1
            return _Decision("quiet_hours", bucket.quiet_suppressed, False), []
        if bucket.last_sent is not None and window > timedelta(0) and moment - bucket.last_sent < window:
            bucket.cooldown_suppressed += 1
            return _Decision("cooldown", bucket.cooldown_suppressed, False), []
        held = bucket.held
        routes = [route for route in self.routes if route.accepts(alert)]
        self._buckets[alert.key] = _Bucket(last_sent=moment)
        if not routes:
            return _Decision("unrouted", held, False), []
        return _Decision("", held, True), routes

    def send(self, alert: Alert | str, title: str | None = None, message: str = "", *,
             severity: Severity | str = Severity.INFO, service: str | None = None, tags: Sequence[str] = (),
             metadata: Mapping[str, Any] | None = None, content_free: bool | None = None,
             click: str | None = None, actions: str | None = None,
             cooldown: timedelta | float | None = None, now: datetime | None = None) -> SendResult:
        """Deliver ``alert``, or a new one built from ``key`` (the first positional) and ``title``.

        ``cooldown`` overrides the manager default for this call (``0`` sends every time). ``now``
        is the clock reading for quiet hours and the cooldown window, so tests can move time.
        """
        moment = _aware(now) if now is not None else self._now()
        item = self._coerce(alert, title, message, severity, service, tags, metadata, content_free, click, actions,
                            moment)
        window = self.cooldown if cooldown is None else _as_timedelta(cooldown)
        with self._lock:
            decision, routes = self._decide(item, moment, window)
        results: list[DeliveryResult] = []
        reason = decision.reason
        delivered = False
        if decision.deliver:
            for route in routes:
                results.append(_safe_send(route.channel, item))
            delivered = any(_any_ok(result) for result in results)
            if not delivered:
                reason = "delivery_failed"
        suppressed = reason in ("cooldown", "quiet_hours")
        record = _record(item, moment, delivered=delivered, suppressed=suppressed, reason=reason,
                         count=decision.count, results=tuple(results))
        try:
            self.history.append(record)
        except Exception:  # noqa: BLE001 - a full disk must not fail a page that already went out
            log.warning("naip.alerts history append failed for %s", item.key)
        _emit_dashboard_event(item, delivered=delivered, suppressed=suppressed, reason=reason)
        return SendResult(delivered=delivered, suppressed=suppressed, reason=reason,
                          suppressed_count=decision.count, record=record, results=tuple(results))

    async def send_async(self, alert: Alert | str, title: str | None = None, message: str = "",
                         **kwargs: Any) -> SendResult:
        return await asyncio.to_thread(self.send, alert, title, message, **kwargs)

    def _coerce(self, alert: Alert | str, title: str | None, message: str, severity: Severity | str,
                service: str | None, tags: Sequence[str], metadata: Mapping[str, Any] | None,
                content_free: bool | None, click: str | None, actions: str | None, moment: datetime) -> Alert:
        if isinstance(alert, Alert):
            if (title is not None or message or tags or metadata or service is not None or content_free is not None
                    or click is not None or actions is not None):
                raise TypeError("pass an Alert or the key and fields, not both")
            service_name = alert.service or self.service
            if service_name == alert.service and alert.created_at == moment:
                return alert
            return replace(alert, service=service_name, created_at=moment)
        if title is None or not str(title).strip():
            raise ValueError("title is required")
        return Alert(key=alert, title=title, message=message, severity=severity,
                     service=service if service is not None else self.service, tags=tuple(tags),
                     metadata=dict(metadata or {}), created_at=moment,
                     content_free=True if content_free is None else content_free,
                     click=click, actions=actions)

    @classmethod
    def from_env(cls, *, channels: Sequence[Channel] | None = None, routes: Sequence[Route] | None = None,
                 history: HistoryStore | None = None, quiet_hours: QuietHours | None = None,
                 cooldown: timedelta | float = DEFAULT_COOLDOWN, service: str | None = None,
                 clock: Any = None) -> AlertManager:
        """Channels, history and quiet hours from the environment.

        ``NAIP_ALERT_NTFY_URL`` (topic URL) and optional ``NAIP_ALERT_NTFY_TOKEN``.
        ``NAIP_ALERT_SLACK_WEBHOOK``. ``NAIP_ALERT_HISTORY_PATH`` (JSONL; memory when unset).
        ``NAIP_ALERT_QUIET_HOURS`` (``22-7`` or ``22:00-07:00``) and ``NAIP_ALERT_TZ``
        (default UTC). With no channel configured, alerts go to stderr.
        Service defaults to ``NAIP_SERVICE``, then ``NAIP_WORKLOAD``, then ``K_SERVICE``.
        """
        if channels is None and routes is None:
            built: list[Channel] = []
            ntfy_url = env_str(names.NAIP_ALERT_NTFY_URL)
            if ntfy_url:
                built.append(NtfyChannel(ntfy_url, token=env_str(names.NAIP_ALERT_NTFY_TOKEN)))
            slack = env_str(names.NAIP_ALERT_SLACK_WEBHOOK)
            if slack:
                built.append(SlackWebhookChannel(slack))
            if not built:
                built.append(ConsoleChannel())
            channels = built
        if history is None:
            path = env_str(names.NAIP_ALERT_HISTORY_PATH)
            history = JsonlHistoryStore(path) if path else InMemoryHistoryStore()
        if quiet_hours is None:
            spec = env_str(names.NAIP_ALERT_QUIET_HOURS)
            if spec:
                tz_name = env_str(names.NAIP_ALERT_TZ, "UTC")
                try:
                    tz: ZoneInfo | str = ZoneInfo(tz_name)
                except ZoneInfoNotFoundError as exc:
                    raise ValueError(f"NAIP_ALERT_TZ={tz_name!r} is not a known timezone") from exc
                quiet_hours = QuietHours.parse(spec, tz)
        if service is None:
            service = env_str(names.NAIP_SERVICE) or env_str(names.NAIP_WORKLOAD) or env_str(names.K_SERVICE)
        return cls(channels, routes=routes, history=history, cooldown=cooldown, quiet_hours=quiet_hours,
                   service=service, clock=clock)


def _emit_dashboard_event(item: Alert, *, delivered: bool, suppressed: bool, reason: str) -> None:
    """One content-free `alert` or `kill` event when naip-obs events are on. Never raises."""
    try:
        from naip.obs.events import emit, enabled
    except ImportError:
        return
    if not enabled():
        return
    try:
        status = "sent" if delivered else ("suppressed" if suppressed else (reason or "failed"))
        kind = "kill" if "kill-switch" in item.tags else "alert"
        severity = item.severity.value if hasattr(item.severity, "value") else str(item.severity)
        emit(kind, name=item.key, severity=severity, status=status, kind=kind,
             tags=",".join(item.tags) if item.tags else None)
    except Exception:
        log.debug("naip.alerts dashboard event failed", exc_info=True)


def _parse_created(value: str) -> datetime:
    return _aware(datetime.fromisoformat(value))
