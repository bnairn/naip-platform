# naip-obs changelog

## 0.8.0 (2027-01-02)
- Every event carries `ts` (unix seconds) so dashboards can compute hours since the last successful run.
  Existing fields are unchanged.
- `record_alert()` and `record_kill()` emit content-free `alert` and `kill` events (key, severity, status,
  kind / by). Titles and message bodies stay off the event.

## 0.7.0 (2026-12-19)
- Request correlation id. `RequestEvents` uses the request's `X-Request-ID` header when it is well-formed
  (1-128 characters from `A-Z a-z 0-9 . _ : -`) and otherwise generates a uuid4 hex. The id is the
  `request_id` of the `http` event and of every JSON log record written during the request, and is echoed in
  the response's `X-Request-ID` header (replacing one the app set). `naip.obs.current_request_id()` returns
  it (`None` outside a request). No new dependency.
- `record_request()` takes an optional `request_id`.
- An unrecognised `NAIP_TRACE_SINK` (e.g. a typo) logs one warning naming the value and the accepted ones
  (`none`, `stdout`, `otlp`, `langfuse`). Tracing stays off, as before, but no longer silently.
- Tests: a failing `run.tool` (error status, `exception` event, failed run span); sibling tool and llm spans
  share the run's trace_id and end after they start; `configure()` with an empty environment followed by a run
  with spans doesn't raise.

## 0.6.0 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links.
- `ObsSettings.from_env()` reads every variable through naip-config (`naip.config.env_str`, `in_cloud()` and
  the `names` constants). New dependency: `naip-config>=0.1.0`. Same variable names, defaults and fields.
- Booleans (`NAIP_CAPTURE_PAYLOADS`, `NAIP_FLUSH_ON_RUN_END`) keep their lenient parse: an unrecognised value
  is false, not a `ConfigError`.
- Values are stripped, and a blank or whitespace-only value counts as unset: the optional fields are `None`
  rather than `""`, and a blank `NAIP_FLUSH_ON_RUN_END` in a Cloud Run job now takes the job default (on)
  where it used to read as off.

## 0.5.0 (2026-12-11)
- `naip.obs.asgi.RequestEvents(app, known_paths=())`: ASGI middleware emitting one `http` event per request
  with the matched route template (never the concrete path), method, status and duration.

## 0.4.0 (2026-12-11)
- `LLMCall.record_usage(usage, model, cost_usd=None)`: a provider-reported charge (e.g. OpenRouter's
  `usage.cost`) overrides the price table on the span and in the `llm` event.

## 0.3.0 (2026-12-11)
- Health and cost events: one OTLP log record per run, LLM call, tool call and HTTP request
  (`naip.obs.events`, `record_request`). Numbers only: names, status, duration, model, tokens,
  cost, trace_id. Sent when `NAIP_EVENTS_ENDPOINT` is set (with `NAIP_EVENTS_USER` /
  `NAIP_EVENTS_TOKEN` for Basic auth); `NAIP_WORKLOAD` groups processes into one app.
- Events work without a trace sink, so an app can send health and cost without sending traces.
- Requires OpenTelemetry 1.40+.

## 0.2.1 (2026-12-11)
- `configure(logs=False)`: tracing only, for apps that already set up their own logging.

## 0.2.0 (2026-12-11)
- Cost on LLM spans now comes from **naip-cost** (the one dated price table) when it's installed; naip-obs no
  longer carries its own table. Without naip-cost, spans record tokens only.
- `record_usage()` uses naip-cost's usage normalisation: 5-minute and 1-hour cache writes priced separately,
  OpenAI cached prompt tokens recognised.

## 0.1.0 (2026-12-10)
- `configure()`: env-aware logging (JSON in the cloud, with trace ids) and OpenTelemetry tracing.
- `RunContext` plus module-level `tool()`, `step()`, `llm()` spans; errors marked and re-raised.
- `LLMCall.record_usage()` for Anthropic/OpenAI usage: tokens, cache tokens, cost (dated price table).
- Langfuse sink over OTLP (verified against Langfuse Cloud), generic OTLP, stdout, or none.
- Privacy-first: no prompt/response text unless `NAIP_CAPTURE_PAYLOADS=true`.
