"""Configuration from the environment, read through naip-config. All optional."""

from __future__ import annotations

from dataclasses import dataclass

from naip.config import env_str, in_cloud, names

_TRUE = ("1", "true", "yes", "on")


def _bool(name: str, default: bool = False) -> bool:
    # Lenient on purpose: an unrecognised value is false, as before naip-config. naip.config.env_bool
    # would raise ConfigError at startup instead.
    value = env_str(name)
    return default if value is None else value.lower() in _TRUE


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
        public_key = env_str(names.LANGFUSE_PUBLIC_KEY)
        secret_key = env_str(names.LANGFUSE_SECRET_KEY)
        sink = env_str(names.NAIP_TRACE_SINK) or ("langfuse" if public_key and secret_key else "none")
        job = env_str(names.CLOUD_RUN_JOB)
        svc = service or env_str(names.NAIP_SERVICE) or env_str(names.K_SERVICE) or job or "app"
        return cls(
            service=svc,
            environment=env_str(names.NAIP_ENV) or ("production" if in_cloud() else "local"),
            sink=sink.lower(),
            capture_payloads=_bool(names.NAIP_CAPTURE_PAYLOADS),
            serverless=_bool(names.NAIP_FLUSH_ON_RUN_END, bool(job)),
            otlp_endpoint=env_str(names.OTEL_EXPORTER_OTLP_TRACES_ENDPOINT),
            langfuse_base_url=env_str(names.LANGFUSE_BASE_URL, "https://us.cloud.langfuse.com").rstrip("/"),
            langfuse_public_key=public_key,
            langfuse_secret_key=secret_key,
            workload=env_str(names.NAIP_WORKLOAD) or svc,
            events_endpoint=env_str(names.NAIP_EVENTS_ENDPOINT),
            events_user=env_str(names.NAIP_EVENTS_USER),
            events_token=env_str(names.NAIP_EVENTS_TOKEN),
        )
