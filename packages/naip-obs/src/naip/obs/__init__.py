"""naip-obs: observability for Nairn AI Projects.

    from naip.obs import configure, get_logger, RunContext

    configure(service="chief-of-staff")          # once at startup: JSON logs in the cloud, OTel tracing if a sink is set
    with RunContext("weekly-reportout", user="bryan") as run:
        with run.tool("search_work", query=q) as t:
            t.set(results=12)
        with run.llm("claude-opus-5-5", purpose="draft") as call:
            resp = client.messages.create(...)
            call.record_usage(resp.usage)        # tokens + cost on the span

Defaults are privacy-first: prompt and response text are never captured unless the app sets
NAIP_CAPTURE_PAYLOADS=true (and Ari never should). With no sink configured, spans are no-ops.

Health and cost events (one per run, LLM call, tool call and HTTP request; numbers only, no content)
go to NAIP_EVENTS_ENDPOINT when it is set: see naip.obs.events.
"""

from naip.obs.asgi import current_request_id
from naip.obs.events import record_request
from naip.obs.logs import configure_logging, get_logger
from naip.obs.pricing import PRICES_AS_OF, cost_usd
from naip.obs.tracing import RunContext, configure, current_trace_id, flush, llm, step, tool

__all__ = ["PRICES_AS_OF", "RunContext", "configure", "configure_logging", "cost_usd", "current_request_id",
           "current_trace_id", "flush", "get_logger", "llm", "record_request", "step", "tool"]
__version__ = "0.7.0"
