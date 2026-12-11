"""Configuration from the environment (until naip-config exists). All optional."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class ObsSettings:
    service: str
    environment: str
    sink: str                 # none | stdout | otlp | langfuse
    capture_payloads: bool    # prompt/response text on spans: off unless explicitly enabled
    serverless: bool          # flush spans when each root run ends (Cloud Run jobs, functions)
    otlp_endpoint: str | None
    langfuse_base_url: str | None
    langfuse_public_key: str | None
    langfuse_secret_key: str | None
    workload: str = "app"               # the app this process belongs to, e.g. "chief-of-staff"
    events_endpoint: str | None = None  # OTLP base URL for health/cost events (Grafana Cloud)
    events_user: str | None = None      # Basic-auth user (Grafana Cloud instance ID)
    events_token: str | None = None

    @classmethod
    def from_env(cls, service: str | None = None) -> ObsSettings:
        langfuse = bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))
        sink = os.environ.get("NAIP_TRACE_SINK") or ("langfuse" if langfuse else "none")
        in_cloud = bool(os.environ.get("K_SERVICE") or os.environ.get("CLOUD_RUN_JOB"))
        svc = (service or os.environ.get("NAIP_SERVICE") or os.environ.get("K_SERVICE")
               or os.environ.get("CLOUD_RUN_JOB") or "app")
        return cls(
            service=svc,
            environment=os.environ.get("NAIP_ENV") or ("production" if in_cloud else "local"),
            sink=sink.lower(),
            capture_payloads=_bool("NAIP_CAPTURE_PAYLOADS"),
            serverless=_bool("NAIP_FLUSH_ON_RUN_END", bool(os.environ.get("CLOUD_RUN_JOB"))),
            otlp_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"),
            langfuse_base_url=(os.environ.get("LANGFUSE_BASE_URL") or "https://us.cloud.langfuse.com").rstrip("/"),
            langfuse_public_key=os.environ.get("LANGFUSE_PUBLIC_KEY"),
            langfuse_secret_key=os.environ.get("LANGFUSE_SECRET_KEY"),
            workload=os.environ.get("NAIP_WORKLOAD") or svc,
            events_endpoint=os.environ.get("NAIP_EVENTS_ENDPOINT") or None,
            events_user=os.environ.get("NAIP_EVENTS_USER") or None,
            events_token=os.environ.get("NAIP_EVENTS_TOKEN") or None,
        )
