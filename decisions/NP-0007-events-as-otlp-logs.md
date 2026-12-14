# NP-0007: Health and cost as OTLP log events to Grafana Cloud; traces to Langfuse

**Status:** Accepted. **Date:** 2026-12-11 (75d3372, naip-obs 0.3.0). Traces to Langfuse date from 2026-12-10
(7443dae).

**Context.** The apps needed run success, errors, latency and LLM cost per workload on a dashboard. Many of them
run as Cloud Run jobs that start, do one run and exit.

**Decision.**
- Detailed traces (spans with `langfuse.*` / `gen_ai.*` attributes) go to Langfuse over OTLP.
- Health and cost go as one OTLP **log record per event** (`run`, `llm`, `tool`, `http`) to an OTLP logs endpoint,
  Grafana Cloud in practice, under `service.namespace = "naip"`. Not metric counters. Each event keeps the
  `trace_id`, so a dashboard row links to the trace in Langfuse.
- Events are off until `NAIP_EVENTS_ENDPOINT` is set, and `emit()` never raises.

**Reason.** From `naip/obs/events.py`: "Why events and not metric counters: Cloud Run jobs start, do one run and
exit, so a cumulative counter usually gets exported once and Prometheus-style `increase()` reads that as zero.
Summing events is exact, and each event keeps its trace_id so a dashboard can link to the full trace." Why
Grafana Cloud and Langfuse in particular is not recorded here; the dashboard text notes both are on free tiers.

**Consequences.**
- The event names and attributes are an interface used by `dashboards/build.py` and naip-control's
  `tools/outcomes.py` (ARCHITECTURE.md, "Event schema"). Renaming a field breaks both silently.
- Grafana's free tier keeps 14 days; longer cost history is in Langfuse.
- Anything that can make an HTTP POST can add events: `uptime.yml` posts `uptime` events with curl (NP-0008).
