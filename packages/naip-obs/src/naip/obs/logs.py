"""Structured logging: JSON lines in the cloud (with trace ids), readable lines locally."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime

_STD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys()) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str) -> None:
        super().__init__()
        self.service = service

    def format(self, record: logging.LogRecord) -> str:
        from naip.obs.asgi import current_request_id
        from naip.obs.tracing import current_span_ids

        out = {"ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
               "severity": record.levelname, "logger": record.name, "message": record.getMessage(),
               "service": self.service}
        trace_id, span_id = current_span_ids()
        if trace_id:
            out["trace_id"], out["span_id"] = trace_id, span_id
        request_id = current_request_id()
        if request_id:
            out["request_id"] = request_id
        out.update({k: v for k, v in vars(record).items() if k not in _STD and not k.startswith("_")})
        if record.exc_info:
            out["exc_type"] = record.exc_info[0].__name__ if record.exc_info[0] else None
            out["stack"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(service: str = "app", json_logs: bool | None = None, level: int = logging.INFO) -> None:
    """Idempotent. json_logs defaults to True in the cloud (Cloud Run / production), False locally."""
    from naip.obs.settings import ObsSettings

    if json_logs is None:
        json_logs = ObsSettings.from_env(service).environment != "local"
    root = logging.getLogger()
    for h in list(root.handlers):
        if getattr(h, "_naip", False):
            root.removeHandler(h)
    handler = logging.StreamHandler(sys.stdout)
    handler._naip = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter(service) if json_logs else
                         logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("urllib3", "httpx", "httpx2", "httpcore", "opentelemetry"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
