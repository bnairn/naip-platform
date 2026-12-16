"""The environment variable names the naip packages read, as constants.

Import a name instead of typing the string, so a typo is an ImportError rather than a variable nobody
sets. The names and defaults match what naip-obs, naip-llm, naip-alerts and naip-embeddings read today; a
rename here fails ``tests/test_config_names.py``.

``DEFAULTS`` holds the fixed default of each variable that has one. Defaults that depend on other
variables are described next to the constant instead.
"""

from __future__ import annotations

# Cloud Run (set by the platform, read to detect the cloud and name the service)
K_SERVICE = "K_SERVICE"
CLOUD_RUN_JOB = "CLOUD_RUN_JOB"

# Shared identity (naip-obs, naip-llm, naip-alerts)
NAIP_SERVICE = "NAIP_SERVICE"        # default: K_SERVICE, then CLOUD_RUN_JOB, then "app"
NAIP_WORKLOAD = "NAIP_WORKLOAD"      # default: the service name
NAIP_ENV = "NAIP_ENV"                # default: "production" in Cloud Run, else "local"

# naip-obs
NAIP_TRACE_SINK = "NAIP_TRACE_SINK"  # none | stdout | otlp | langfuse; default "langfuse" when both keys are set
NAIP_CAPTURE_PAYLOADS = "NAIP_CAPTURE_PAYLOADS"
NAIP_FLUSH_ON_RUN_END = "NAIP_FLUSH_ON_RUN_END"  # default: on in a Cloud Run job, else off
OTEL_EXPORTER_OTLP_TRACES_ENDPOINT = "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"
LANGFUSE_BASE_URL = "LANGFUSE_BASE_URL"
LANGFUSE_PUBLIC_KEY = "LANGFUSE_PUBLIC_KEY"
LANGFUSE_SECRET_KEY = "LANGFUSE_SECRET_KEY"
NAIP_EVENTS_ENDPOINT = "NAIP_EVENTS_ENDPOINT"
NAIP_EVENTS_USER = "NAIP_EVENTS_USER"
NAIP_EVENTS_TOKEN = "NAIP_EVENTS_TOKEN"

# naip-llm (model defaults stay in naip-llm)
NAIP_LLM_BACKEND = "NAIP_LLM_BACKEND"
NAIP_LLM_MODEL = "NAIP_LLM_MODEL"
NAIP_LLM_FALLBACK_MODELS = "NAIP_LLM_FALLBACK_MODELS"  # comma-separated
NAIP_LLM_EFFORT = "NAIP_LLM_EFFORT"
NAIP_LLM_TIMEOUT = "NAIP_LLM_TIMEOUT"
NAIP_LLM_MAX_RETRIES = "NAIP_LLM_MAX_RETRIES"
NAIP_LLM_BASE_URL = "NAIP_LLM_BASE_URL"  # default: http://localhost:11434/v1 for ollama, else the SDK's
OPENROUTER_BASE_URL = "OPENROUTER_BASE_URL"
OPENROUTER_API_KEY = "OPENROUTER_API_KEY"

# naip-alerts
NAIP_ALERT_NTFY_URL = "NAIP_ALERT_NTFY_URL"
NAIP_ALERT_NTFY_TOKEN = "NAIP_ALERT_NTFY_TOKEN"
NAIP_ALERT_SLACK_WEBHOOK = "NAIP_ALERT_SLACK_WEBHOOK"
NAIP_ALERT_HISTORY_PATH = "NAIP_ALERT_HISTORY_PATH"
NAIP_ALERT_QUIET_HOURS = "NAIP_ALERT_QUIET_HOURS"
NAIP_ALERT_TZ = "NAIP_ALERT_TZ"
NAIP_HEARTBEAT_URL = "NAIP_HEARTBEAT_URL"

# naip-embeddings (reads them as string literals, so it works with naip-config releases that predate these)
NAIP_EMBED_PROVIDER = "NAIP_EMBED_PROVIDER"      # openai | voyage
NAIP_EMBED_MODEL = "NAIP_EMBED_MODEL"            # default: text-embedding-3-small for openai, voyage-3.5 for voyage
NAIP_EMBED_DIMENSIONS = "NAIP_EMBED_DIMENSIONS"  # default: unset (the model's own size)
NAIP_EMBED_BASE_URL = "NAIP_EMBED_BASE_URL"      # an OpenAI-compatible endpoint; default: OpenAI's API
NAIP_EMBED_CACHE = "NAIP_EMBED_CACHE"            # memory | none | sqlite:<path>
OPENAI_API_KEY = "OPENAI_API_KEY"
VOYAGE_API_KEY = "VOYAGE_API_KEY"

# naip-cost reads no environment variables.

# Neo4j (apps; naip.config.settings.Neo4jConfig)
NEO4J_URI = "NEO4J_URI"
NEO4J_USERNAME = "NEO4J_USERNAME"
NEO4J_PASSWORD = "NEO4J_PASSWORD"
NEO4J_DATABASE = "NEO4J_DATABASE"

DEFAULTS: dict[str, str] = {
    NAIP_CAPTURE_PAYLOADS: "false",
    LANGFUSE_BASE_URL: "https://us.cloud.langfuse.com",
    NAIP_LLM_BACKEND: "anthropic",
    NAIP_LLM_TIMEOUT: "600",
    NAIP_LLM_MAX_RETRIES: "2",
    OPENROUTER_BASE_URL: "https://openrouter.ai/api/v1",
    NAIP_ALERT_TZ: "UTC",
    NEO4J_DATABASE: "neo4j",
    NAIP_EMBED_PROVIDER: "openai",
    NAIP_EMBED_CACHE: "memory",
}

ALL_NAMES: tuple[str, ...] = tuple(
    value for key, value in sorted(globals().items()) if key.isupper() and isinstance(value, str) and key == value
)
