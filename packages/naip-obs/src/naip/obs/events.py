"""Health and cost events: one record per run, LLM call, tool call or HTTP request.

Events go to an OTLP logs endpoint (Grafana Cloud in our setup) when NAIP_EVENTS_ENDPOINT is set.
Each event carries only names, statuses, durations, models, token counts and cost: never prompt,
response, message or user content. That makes them safe to send from every app, Ari included.

Why events and not metric counters: Cloud Run jobs start, do one run and exit, so a cumulative
counter usually gets exported once and Prometheus-style `increase()` reads that as zero. Summing
events is exact, and each event keeps its trace_id so a dashboard can link to the full trace.

Every event has: event, workload (the app, e.g. "chief-of-staff"), component (the process, e.g.
"cos-prep"), environment, `ts` (unix seconds, for "last successful run" queries), and the fields
listed on each helper below.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Any

from naip.obs.settings import ObsSettings

log = logging.getLogger("naip.obs")

_lock = threading.Lock()
_provider = None
_logger = None
_base: dict[str, Any] = {}


def configure_events(s: ObsSettings, exporter=None) -> bool:
    """Attach the OTLP log exporter. Returns True if events will be sent."""
    global _provider, _logger
    with _lock:
        if _provider is not None:
            return True
        if exporter is None:
            if not s.events_endpoint:
                return False
            from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

            headers = {}
            if s.events_user and s.events_token:
                auth = base64.b64encode(f"{s.events_user}:{s.events_token}".encode()).decode()
                headers["Authorization"] = f"Basic {auth}"
            exporter = OTLPLogExporter(endpoint=f"{s.events_endpoint.rstrip('/')}/v1/logs",
                                       headers=headers, timeout=10)
        from opentelemetry.sdk._logs import LoggerProvider
        from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
        from opentelemetry.sdk.resources import Resource

        provider = LoggerProvider(resource=Resource.create({
            "service.name": s.service, "service.namespace": "naip",
            "deployment.environment": s.environment}))
        provider.add_log_record_processor(BatchLogRecordProcessor(exporter, schedule_delay_millis=5000))
        _logger = provider.get_logger("naip.events")
        _base.update(workload=s.workload, component=s.service, environment=s.environment)
        _provider = provider
        log.info("naip.obs events on: workload=%s component=%s", s.workload, s.service)
        return True


def enabled() -> bool:
    return _provider is not None


def flush(timeout_millis: int = 5000) -> None:
    if _provider is not None:
        _provider.force_flush(timeout_millis)


def emit(event: str, **fields: Any) -> None:
    """Send one event. Never raises: observability must not break the app."""
    if _provider is None:
        return
    try:
        attrs = {**_base, "event": event, "ts": round(time.time(), 3)}
        for k, v in fields.items():
            if v is None:
                continue
            attrs[k] = v if isinstance(v, (str, bool, int, float)) else str(v)
        from opentelemetry._logs import SeverityNumber

        _logger.emit(body=event, attributes=attrs, timestamp=time.time_ns(),
                     severity_number=SeverityNumber.INFO, severity_text="INFO")
    except Exception:  # pragma: no cover - defensive
        log.debug("naip.obs: event emit failed", exc_info=True)


def record_request(route: str, method: str, status_code: int, seconds: float, request_id: str | None = None) -> None:
    """An HTTP request. Pass the route *template* (e.g. "/conversations/{id}"), never the raw path."""
    emit("http", route=route, method=method, status_code=int(status_code),
         status="error" if status_code >= 500 else "ok", duration_s=round(seconds, 4), request_id=request_id)


def record_alert(name: str, *, severity: str = "info", status: str = "sent", kind: str = "alert") -> None:
    """One alert outcome. `name` is the operational key, never the title or the message body."""
    emit("alert", name=name, severity=severity, status=status, kind=kind)


def record_kill(name: str, *, status: str = "tripped", by: str | None = None) -> None:
    """One kill-switch transition. `name` and `by` are codes (e.g. trip / drawdown), never amounts or ids."""
    emit("kill", name=name, status=status, by=by)
