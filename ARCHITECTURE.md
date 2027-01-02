# Architecture

What is built on `main` as of 2026-12-16. For usage see the [README](README.md); for the release steps see
[docs/RELEASING.md](docs/RELEASING.md); for why things are this way see [decisions/](decisions/README.md).

naip-platform is not a service. Nothing here runs on its own except six GitHub Actions workflows and, once
installed on the naip-agents VM, the uptime timer in `deploy/vm/`. It holds:

1. Eleven Python libraries (`packages/naip-*`) that the apps install from PyPI (NP-0017).
2. A copier template (`template/`, `copier.yml`) for new apps.
3. Release tooling (`scripts/release.py`, `releases/consumers.json`, `release.yml`, `propagate-pins.yml`).
4. Grafana dashboards as code (`dashboards/build.py`: ecosystem, overview, workload detail), Grafana
   alert rules for naip-invest paper and live jobs (`dashboards/alerts.py`), and an uptime
   check (`scripts/uptime.py` on the naip-agents VM, with `uptime.yml` as a backstop).

```
                 app (companion/Ari, chief-of-staff, workgraph, n886b-digital-twin, swon, naip-invest,
                      template apps)
                   │ installs naip-* from PyPI as ranges: "naip-obs>=0.6.0,<0.7"
                   ▼
   naip-llm ──► naip-obs ──(optional)──► naip-cost          naip-alerts (no naip deps)
      │            │  spans ─────────────► Langfuse (OTLP traces)
      └──► naip-cost  events ────────────► Grafana Cloud Loki (OTLP logs) ◄── scripts/uptime.py (VM, 5 min), uptime.yml
                                                 │
                      dashboards/build.py ──► "naip: ecosystem", "naip: overview", "naip: workload detail"
                      dashboards/alerts.py ──► Grafana rules: naip-invest paper and live jobs missed or failed → ntfy
                      naip-control tools/outcomes.py reads the same events (H14–H16)
   naip-evals (CI only; optional naip-cost, naip-llm)
   naip-config (no naip deps): naip-obs, naip-llm, naip-alerts, naip-neo4j and naip-embeddings read the environment through it
   naip-neo4j ──► naip-config; ──(optional)──► naip-obs step spans; ──► Neo4j / Aura (neo4j driver)
   naip-kg-schema ──► naip-neo4j (client, sessions); writes NaipSchemaMigration nodes into each app's own graph
   naip-agent-kit ──► naip-llm (every model call), naip-obs (step/tool spans, `approval` events), pydantic;
                      naip.agent_kit.mcp ──► an app's MCP servers (Streamable HTTP, urllib)
   naip-embeddings ──► naip-obs llm spans/events, naip-cost, naip-config; ──► OpenAI (or compatible) / Voyage;
                       search() queries a Neo4j vector index through the app's own driver or session
   naip-slack ──► naip-obs (get_logger); naip.slack.approvals ──► naip-agent-kit Approvals;
                  ──► Slack Web API (views.open, chat.update; urllib); [starlette] extra for the route
```

## The workspace

One `uv` workspace (root `pyproject.toml`, `members = ["packages/*"]`). The root project `naip-platform`
(version `0.0.0`, never released) depends on all eleven packages as workspace sources (naip-config with its
`settings` extra, naip-slack with `starlette`) so one `uv sync --locked` installs everything for tests. One `uv.lock` covers the workspace. `[tool.uv] exclude-newer = "7 days"` keeps
the resolver off anything published in the last week.

Every package:

- has its own `pyproject.toml` (hatchling build, `requires-python >= 3.11`), `CHANGELOG.md`, `src/naip/<name>/`
  and `tests/`;
- ships into the shared `naip` namespace: there is no `src/naip/__init__.py`, so `naip.obs`, `naip.cost`, ...
  coexist as an implicit namespace package across separately installed wheels;
- is versioned on its own. The version is in `pyproject.toml` and repeated as `__version__` in the package's
  `__init__.py`; `tests/test_versions.py` fails if the two differ for any package.

Versions on `main` (each has a tag and is on PyPI, NP-0017): naip-obs 0.8.0, naip-cost 0.3.2, naip-config
0.2.0, naip-llm 0.4.0, naip-alerts 0.3.0, naip-neo4j 0.1.1, naip-evals 0.1.1, naip-agent-kit 0.4.0,
naip-embeddings 0.2.0, naip-kg-schema 0.1.0 and naip-slack 0.2.0. Each package publishes from its own
`pypi-<package>` GitHub environment, which only allows deployments from `main` (NP-0017). A new package's environment has to exist,
with that limit, before its first release run, or GitHub creates it without one (#91, `docs/RELEASING.md`).

## Packages

### naip-obs (`packages/naip-obs`)

Logs, traces and health/cost events. Runtime deps: `opentelemetry-api`, `-sdk`, `-exporter-otlp-proto-http`.

| Module | What |
|---|---|
| `settings.py` | `ObsSettings.from_env()`: every setting comes from the environment (table below). |
| `logs.py` | `configure_logging()`: JSON lines to stdout with `trace_id`/`span_id` (and `request_id` inside a `RequestEvents` request) outside `local`, plain text locally. |
| `tracing.py` | `configure()`, `RunContext`, `tool()`, `step()`, `llm()`, `flush()`, `current_trace_id()`. OTel spans with `langfuse.*` and `gen_ai.*` attributes. |
| `events.py` | `emit()`, `record_request()`, `configure_events()`. One OTLP log record per run, tool call, LLM call and HTTP request. |
| `asgi.py` | `RequestEvents(app)`: ASGI middleware, one `http` event per request with the route *template*. `current_request_id()`: the request's correlation id (below). |
| `pricing.py` | `cost_usd()`, `PRICES_AS_OF`: re-exports naip-cost if it is installed; otherwise cost is `None`. naip-obs has no price table of its own. |

Public API (`naip.obs.__all__`): `configure`, `configure_logging`, `get_logger`, `RunContext`, `tool`, `step`,
`llm`, `flush`, `current_trace_id`, `current_request_id`, `record_request`, `cost_usd`, `PRICES_AS_OF`.
`naip.obs.asgi.RequestEvents` is imported from its module.

Request correlation id: `RequestEvents` takes the request's `X-Request-ID` header when it is 1-128 characters
from `A-Z a-z 0-9 . _ : -`, and otherwise generates a uuid4 hex (a malformed header is replaced, not
rejected). It holds the id in a contextvar for the request (`current_request_id()`; `None` outside one),
adds it as `request_id` to JSON log records written during the request and to the `http` event, and sets it
as the response's `X-Request-ID` header, replacing any the app set. No new dependency.

`configure()` runs once per process (later calls return the first settings). Trace sink: `NAIP_TRACE_SINK`
(`none|stdout|otlp|langfuse`), defaulting to `langfuse` when both Langfuse keys are set and `none` otherwise;
with `none`, spans are no-ops. Any other value logs a warning naming it and the accepted ones, and also turns
tracing off. There is no Neo4j trace sink (NP-0018). Events are independent of the trace sink: they turn on when
`NAIP_EVENTS_ENDPOINT` is set. `RunContext.__exit__` flushes spans and events when `serverless` is on
(`NAIP_FLUSH_ON_RUN_END`, default on when `CLOUD_RUN_JOB` is set). An exception marks the span as an error and
is re-raised; `emit()` never raises.

| Env | Default | Meaning |
|---|---|---|
| `NAIP_SERVICE` | `K_SERVICE`, `CLOUD_RUN_JOB`, else `app` | `service.name`; the `component` on events |
| `NAIP_WORKLOAD` | the service name | `workload` on events (the app, e.g. `chief-of-staff`) |
| `NAIP_ENV` | `production` on Cloud Run, else `local` | `deployment.environment`, `environment` on events |
| `NAIP_TRACE_SINK` | see above | where spans go |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | base `https://us.cloud.langfuse.com` | Langfuse OTLP endpoint `<base>/api/public/otel/v1/traces` |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | OTel default | endpoint for the `otlp` sink |
| `NAIP_CAPTURE_PAYLOADS` | `false` | attach input/output text to spans (`span.input()`/`.output()`, truncated to 50,000 chars) |
| `NAIP_FLUSH_ON_RUN_END` | `true` on Cloud Run jobs | flush at the end of each `RunContext` |
| `NAIP_EVENTS_ENDPOINT` | unset (events off) | OTLP base URL; records go to `<base>/v1/logs` |
| `NAIP_EVENTS_USER`, `NAIP_EVENTS_TOKEN` | unset | Basic auth for the events endpoint (Grafana Cloud instance ID and token) |

#### Event schema

Events are OTLP log records with body = the event name and these attributes. The resource carries
`service.name` = the component, `service.namespace = "naip"` and `deployment.environment`. Fields whose value is
`None` are omitted; non-scalar values are stringified. The dashboards select `{service_namespace="naip"}` and
filter on `event`, so these names and attributes are an interface: renaming one breaks `dashboards/build.py`
and naip-control's `tools/outcomes.py`.

Every event also carries `ts` (unix seconds) so a dashboard can compute hours since the last successful run.

| `event` | Emitted by | Attributes (besides `workload`, `component`, `environment`, `ts`) |
|---|---|---|
| `run` | `RunContext` exit | `name`, `status` (`ok`/`error`), `error_type`, `duration_s`, `trace_id` |
| `llm` | `llm()` exit (and so every naip-llm attempt and every naip-embeddings request, which has `tokens_out=0`) | `purpose`, `name` (same value), `status`, `error_type`, `duration_s`, `trace_id`, `model`, `tokens_in`, `tokens_out`, `tokens_cache_read`, `tokens_cache_write`, `cost_usd` (the last five only after `record_usage()`) |
| `tool` | `tool()` exit | `name`, `status`, `error_type`, `duration_s`, `trace_id` |
| `http` | `record_request()` / `RequestEvents` | `route` (template, `other` when unmatched), `method`, `status_code`, `status` (`error` when ≥ 500), `duration_s`, `request_id` (from `RequestEvents`, or when passed to `record_request()`) |
| `approval` | naip-agent-kit `Approvals.request()` / `decide()`, once per transition | `action`, `status` (`requested`, `refused`, `approved`, `rejected`, `executed`, `failed`, `expired`), `seconds_to_decision` (from the request to the decision; decisions and expiry only). Never the payload, the description or the user |
| `alert` | `record_alert()`, and naip-alerts `send()` when naip-obs events are on | `name` (the alert key), `severity`, `status` (`sent`, `suppressed`, `delivery_failed`, …), `kind` (`alert`), `tags`. Never the title or the message |
| `kill` | `record_kill()`, and naip-alerts `send()` when the alert is tagged `kill-switch` | `name`, `status`, `kind` (`kill`), `by` (when the app passed it), `tags`. Never amounts, symbols or user ids |
| `uptime` | `scripts/uptime.py` and `.github/workflows/uptime.yml` (not the library) | `target`, `status` (`ok` when the HTTP code matches the expected one), `status_code` (`000` when no HTTP answer came back), `duration_s`, `source` (`vm` or `github`); `component = "uptime-check"`, `environment = "production"` |

`step()` opens a span but emits no event. No package emits an `eval` event: `tools/outcomes.py` queries
`event="eval"` with a `score` field for H15, so an app that wants a score must emit one itself (for example with
`naip.obs.events.emit("eval", suite=..., score=..., cases=..., passed=...)`). Until then H15 reads "no data".

No event carries prompt, response, message or user text, and `http` never carries the concrete path.

### naip-cost (`packages/naip-cost`)

The one price table, usage normalisation, a ledger and a budget guard. No dependencies.

- `pricing.py`: `MODEL_PRICES` (USD per million tokens: Claude, OpenAI chat, xAI Grok, and OpenAI and Voyage embeddings,
  which are input only), `PRICES_AS_OF` (`"2026-12-16"`), `ModelPrice`, `LongContextTier`, `price_for()`. Cache reads default to 0.1× input, 5-minute writes 1.25×, 1-hour writes 2×,
  unless a model lists its own cache-read rate. A long-context tier (Haiku 5.5 above 100K prompt tokens) reprices
  the whole call. The module docstring cites each source with a date. `price_for()` also resolves OpenRouter-style
  `anthropic/`, `openai/` and `x-ai/` ids to the bare id (`PROVIDER_PREFIXES`).
- `usage.py`: `Usage`, `normalize_usage()` (Anthropic usage including the 5m/1h cache-write split, OpenAI usage
  including cached tokens, or a dict), `compute_cost(model, usage=None, **tokens)` (token keywords are the
  `Usage` fields: `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_5m_tokens`,
  `cache_write_1h_tokens`).
- `ledger.py`: `Ledger` (`memory` or `jsonl` sink) with app/feature/user/run attribution and
  `summary(group_by=...)`; entries are stamped in UTC and a timezone-naive `since` is read as UTC; `Ledger.budget()` returns a `BudgetGuard` (daily/monthly hard caps raising
  `BudgetExceeded`, an `on_soft` callback once per window at `soft_ratio`, default 0.8).
  There is no shared (Postgres) sink (NP-0018), so a budget is per process: each instance enforces its own cap,
  and the `jsonl` sink's lock covers threads in one process, not processes sharing a file.

naip-obs, naip-llm and naip-evals all price through `compute_cost()`, so a price change here reaches every span,
event, ledger entry and budget after a release.

### naip-llm (`packages/naip-llm`)

The one way apps call a model. Deps: `naip-obs>=0.4.0`, `naip-cost>=0.2.0`, `anthropic>=2.14`, `pydantic>=2.7`;
extra `openai` adds `openai>=2.0` for the OpenRouter/OpenAI/Ollama backends.

- `client.py`: `LLM` (`from_env()`, `call()`, `stream()`), `Result`, `Stream`, `is_retryable()`.
- `backends.py`: `AnthropicBackend`, `OpenAIBackend`, `Raw` (the normalised provider response).
- `errors.py`: `LLMError` and its subclasses `TruncatedResponse`, `Refused`, `InvalidOutput`, `ModelUnavailable`.

Policy (from `client.py`): each attempt is a naip-obs `llm()` span, so it produces an `llm` event. Retryable
errors (408/409/429/5xx, connection, timeout, after the SDK's own retries) and refusals move to the next fallback
model; a `max_tokens` stop raises `TruncatedResponse`; structured output that fails validation is retried once on
the same model, then `InvalidOutput`. Backends don't validate structured output (the Anthropic backend sends the
schema in `output_config.format` via `messages.create`, not `messages.parse`): `LLM` records usage and spend and
checks the stop reason first, then validates `Raw.text`, so a cut-off or refused answer is never a validation
error and every billed call is recorded. An optional naip-cost budget is checked before the call and an optional
ledger records spend after it. Configuration is `NAIP_LLM_*` (README table); the app name defaults to
`NAIP_WORKLOAD`.

### naip-evals (`packages/naip-evals`)

CI regression checks with no network and no API spend unless an app passes a judge. No required dependencies;
it imports naip-cost (cost of a recorded call) and naip-llm (`Raw`) lazily when they are installed.

- `model.py`, `runner.py`: `EvalCase`, `EvalSuite`, `run_suite()`/`run_suite_async()`, `SuiteReport`
  (`assert_passed()` raises with a markdown report).
- `checks.py`: `Contains`, `NotContains`, `MatchesRegex`, `ValidJson`, `HasCacheControl`, `CacheControlPreserved`,
  `HasCacheHit`, `MaxCostUsd`, `MaxLatencyMs`, `MaxTokens`, `ModelAllowed`, `ModelForbidden`, `ToolCalled`,
  `ToolNotCalled`, `NoPayloadLeakage`, `CustomCheck`, `LLMJudgeCheck`.
- `record.py`, `view.py`: `RecordingClient`/`RecordingBackend` stand in for a provider SDK or a naip-llm backend
  and capture the outgoing request, so a check can assert on what would have been sent.

It does not emit events (see the `eval` note above).

### naip-alerts (`packages/naip-alerts`)

Pages and a dead-man's switch. Standard library only (`_http.py` wraps `urllib`).

- `channels.py`: `NtfyChannel` (including ntfy `Click` and `Actions` headers, `auth_headers()` and `post()`),
  `SlackWebhookChannel`, `ConsoleChannel`, `MemoryChannel`, `CompositeChannel`.
- `manager.py`: `AlertManager.from_env()`, `send()`, `QuietHours`, `Route`. Quiet hours hold non-critical alerts;
  critical still pages. `content_free` is on by default: the message body is neither sent nor written to history.
  `send()` also takes `click` and `actions` for ntfy; those headers are omitted when the alert is content-free.
- `history.py`: `JsonlHistoryStore` (append-only JSONL, so the log and cooldowns survive a restart),
  `InMemoryHistoryStore`.
- `heartbeat.py`: `HeartbeatClient.from_env()` (`NAIP_HEARTBEAT_URL`; unset means a no-op), `.track()` pings
  start, then ok or fail (Better Stack skips the start ping), and re-raises the job's exception; an unreachable
  endpoint logs a warning and does not fail the job.

### naip-config (`packages/naip-config`)

One way to read settings. The core is standard library only; the `settings` extra adds `pydantic-settings`.
It never fetches secrets: they arrive as environment variables.

- `_env.py` (re-exported from `naip.config`): `env_str`, `env_bool`, `env_int`, `env_float`, `env_list`,
  `require(*names)` (one `ConfigError` listing every missing variable), `redacted(mapping)` (masks keys that
  are or end in `_KEY`, `_PASSWORD`, `_SECRET`, `_TOKEN`, `_WEBHOOK`), `is_secret()`, `in_cloud()`.
- `names.py`: a constant for every environment variable naip-obs, naip-llm, naip-alerts and naip-embeddings
  read, plus `NEO4J_*`, and `DEFAULTS`. `tests/test_config_names.py` scans the other packages' sources (reads
  by constant, or by string literal through `os.environ`, a local `_env` helper or the `env_*` readers), so a
  variable a package starts reading without a constant here, or a rename, fails CI. The `NAIP_EMBED_*`,
  `OPENAI_API_KEY` and `VOYAGE_API_KEY` constants are new in 0.2.0.
- `settings.py` (extra): `NaipSettings` (`.env` if present, unknown variables ignored, `ConfigError` on a
  missing or bad field, secret-looking fields masked in `repr()`), `BaseAppSettings` (`APP_ENV`, `LOG_LEVEL`),
  the `Neo4jConfig` mixin and `settings_for(cls)` (cached `get_settings()`).

naip-obs, naip-llm and naip-alerts read every environment variable through the core readers and `names`
constants (#36), and depend on `naip-config>=0.1.0`; naip-cost reads none. Each of the four has a test
listing the variables it reads. Where a package parsed more leniently than the core, it keeps its parsing:
naip-obs's booleans treat an unrecognised value as false instead of raising `ConfigError`. Blank and
whitespace-only values now count as unset everywhere. Apps get naip-config from PyPI through those packages'
dependencies; they list it themselves only to use it directly (the `settings` extra, for example).

### naip-neo4j (`packages/naip-neo4j`)

One Neo4j driver wrapper. Deps: `neo4j>=5.20`, `naip-config>=0.1.0` (core only); naip-obs is optional.

- `_base.py`: what sync and async share. `ClientBase` reads `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`
  (`require()`, one `ConfigError` for every missing one) and `NEO4J_DATABASE` (default `neo4j`); arguments
  override them. Aura-safe driver defaults from workgraph's `db.py`: liveness check 30 s, connection lifetime
  900 s, acquisition timeout 60 s, managed-transaction retry time 30 s, keep-alive; each is an argument, and
  other driver options pass through. Also `RETRYABLE_ERRORS` (`SessionExpired`, `ServiceUnavailable`,
  `TransientError`), the backoff, the counters dict and the span.
- `client.py`: `Neo4j` (lazy, thread-safe driver; `verify()` never raises; `session()`; `read`/`write` via
  `execute_query` with `RoutingControl.READ`/`WRITE`; `batch()` one `execute_query` per `batch_size` rows as
  `$rows`; `run_retryable(fn)` for plain `session.run` code, at most 3 attempts with a doubling delay capped at
  10 s, reopening the driver between attempts), `get_client()`, `close_all()`.
- `aio.py`: `AsyncNeo4j` (`read`, `write`, `verify`, `session`), `get_async_client()`, `aclose_all()`.
- `_json.py`: `jsonable()` for nodes, relationships, paths, temporal and spatial values, records and bytes.

With naip-obs installed, `read`, `write` and `batch` open a `step` span named `neo4j.<op>` (so no event; the
event schema above is unchanged) with the query shape (string literals masked, 200 characters), the database
and counts. Parameter values are never recorded. Tests use a fake driver; `tests/test_neo4j_integration.py`
runs only when `NEO4J_URI` is set, and CI doesn't set it.

### naip-kg-schema (`packages/naip-kg-schema`)

Neo4j schema as code (PRD `docs/prd/69-naip-kg-schema.md`). Deps: `naip-neo4j>=0.1.1` only. It takes a
naip-neo4j client and uses `client.session()` with auto-commit `session.run`, never `write()` (managed
transactions can't hold schema commands mixed with data, or `CALL { } IN TRANSACTIONS`).

- `objects.py`: frozen dataclasses `UniqueConstraint`, `KeyConstraint`, `ExistsConstraint`, `RangeIndex`,
  `TextIndex`, `FulltextIndex`, `VectorIndex` (`rel=True` for relationship types), each with `statement()` (one
  named `CREATE ... IF NOT EXISTS`); `Schema` (rejects duplicate names; `statements()`).
- `plan.py`: `plan()` reads `SHOW CONSTRAINTS YIELD *` and `SHOW INDEXES YIELD *` (standard columns only, so
  Neo4j-compatible servers work; vector dimensions and similarity come from `options.indexConfig`, never from
  `createStatement`) into a `SchemaPlan` (`missing`, `present`, `changed` as `Change` records, `undeclared`,
  `not_online`, `clean`). A declared object with no live namesake but a live twin of the same definition is a
  `Change` with `field="name"`. `undeclared` leaves out constraint-backing indexes, `LOOKUP` indexes and
  `naip_schema_migration_version`. `apply()` creates `missing` objects only: `SchemaDrift` on a changed object
  unless `allow_drift`, and a count-only preflight per new uniqueness/key/existence constraint that raises
  `SchemaConflict` before any `CREATE`. It never sends `DROP`. `wait=True` runs `CALL db.awaitIndexes(<s>)`.
- `migrations.py`: `Migration` (`from_cypher`, `from_callable`; sha256 checksum), `load_dir`
  (`^(\d+)_(\w+)\.cypher$`, integer versions, duplicates raise), `status` (`applied`, `pending`, `modified`,
  `unknown`), `migrate` (each statement its own `session.run`; a `(:NaipSchemaMigration {version, name, checksum,
  applied_at, duration_ms, baseline})` node after the last one succeeds; `allow_modified` stores the new checksum
  without rerunning; `dry_run`), `baseline(up_to=)`. `migrate` and `baseline` create the uniqueness constraint on
  `NaipSchemaMigration.version`. No lock across processes and no down-migrations.
- `_cypher.py`: `split_statements()` (`;` outside comments and quoted strings) and identifier quoting.
- `cli.py`, `__main__.py`: `python -m naip.kg_schema plan|apply|status|migrate|baseline` with argparse and
  naip-neo4j's `get_client()`; `plan` and `status` exit 1 when not clean. A `Neo4jError` exits 1 and prints its
  type and code only.

Logs go to the standard `logging` logger `naip.kg_schema`, with names, labels, properties, versions and counts
only (a driver error by type). No naip-obs event, so the event schema above is unchanged. Tests use a fake
client with canned `YIELD *` rows; `tests/test_kg_schema_integration.py` runs only when `NEO4J_URI` and
`NAIP_KG_SCHEMA_IT=1` are set, and skips a database that already holds `NaipSchemaMigration` records. The
template doesn't include it (PRD open question 5).

### naip-embeddings (`packages/naip-embeddings`)

One sync embedding client (PRD `docs/prd/68-naip-embeddings.md`). Deps: `naip-obs>=0.6.0`, `naip-cost>=0.3.0`,
`naip-config>=0.1.0`; extras `openai` (`openai>=2.0`, `tiktoken`) and `voyage` (`voyageai`). The SDKs are
imported only when a provider builds its client.

- `embedder.py`: `Embedder` (`from_env()`, `embed()`, `embed_query()`), `EmbedResult`, `EmbedUsage`.
- `providers.py`: the `Provider` protocol (`name`, `cache_id`, `uses_input_type`, `max_batch_inputs`,
  `max_batch_tokens`, `embed()`), `OpenAIProvider` (OpenAI or a compatible `base_url`), `VoyageProvider`,
  `FakeProvider` (tests), `ProviderResponse`.
- `cache.py`: `cache_key()`, the `Cache` protocol, `MemoryCache` (default: an LRU of `array('d')` vectors bounded
  by `max_bytes`, 32 MiB, and `maxsize`, 10,000), `SqliteCache` (one table `embeddings(key, vector)`), `NoCache`.
- `_truncate.py`: model token limits and `truncate()`: exact with `tiktoken` for OpenAI models, else 3
  characters per token (also when `tiktoken` can't load, with one warning per process).
- `_search.py`: `search()` / `asearch()` and `SearchHit`: one fixed, parameterised Cypher statement over
  `db.index.vector.queryNodes` (index name, `k * overfetch`, an equality `match` map, the returned
  `properties` and `exclude`), then the app's `filter` and `rescore` callbacks in Python, sorted and cut to `k`.
  Takes a sync or async neo4j driver, session or naip-neo4j client by duck typing; the package doesn't
  depend on the neo4j driver. A text query is embedded once with `embed_query()` (in a worker thread for
  `asearch()`).
- `errors.py`: `EmbeddingError` (wrong vector count) and `ProviderError` (the provider rejected a request; the
  SDK's exception is on `.original`, not chained, because its message can echo the input).

`embed()` prepares each text (blank becomes `" "`, cut to `max_tokens`), looks every key up in the cache, and sends
the misses (each distinct text once) in input order, in batches under `batch_size` and the provider's token
limit. The cache key is the SHA-256 of `json.dumps([cache_id, model, dimensions, input_type, text])`, with
`input_type` keyed as `null` for providers that ignore it (OpenAI); `cache_id` is `openai`, `openai:<host>` or
`voyage`. Retries are the SDK's (`max_retries`). With `skip_failures=True`, a rejected batch is retried one input
at a time and failures come back as `None`; they are not cached. Each request is a naip-obs `llm()` span (so
one `llm` event, `tokens_out=0`, cost from naip-cost); a budget guard is checked before it and a ledger and
`on_usage` hook record it after. Input text, vectors and provider error messages are never attached to spans,
events or logs, whatever `NAIP_CAPTURE_PAYLOADS` says. `from_env()` reads `NAIP_EMBED_*`, `OPENAI_API_KEY` and
`VOYAGE_API_KEY` through naip-config's readers by string literal, so it runs on naip-config 0.1.1.

### naip-agent-kit (`packages/naip-agent-kit`)

One model-driven tool loop, a tool registry and an approval gate (PRD `docs/prd/72-naip-agent-kit.md`). Deps:
`naip-llm>=0.3.0`, `naip-obs>=0.6.0`, `pydantic>=2.7`; it imports no provider SDK, web framework or agent framework
(a test scans the source).

- `agent.py`: `Agent(llm, tools, ...)` with `run()` (returns `AgentResult`: `text`, `stop`, `steps`, `calls`,
  `messages`, `container_id`) and `stream()` (yields `ServerToolFinished` per server tool result block,
  `ToolStarted`, `ToolFinished`, text deltas, `Done`). On Anthropic, once a response names a code-execution
  `container`, every later call in the run passes `container=<its id>`. Every step that offers
  tools is an `llm.call(..., raise_on_truncation=False)`; text streams through `llm.stream` only from `finalize`
  or a call without tools (`on_max_steps="final_call"`, `fallback_without_tools`), because naip-llm's OpenAI
  stream drops tool-call deltas. `stop` is `done`, `max_steps`, `refused` (naip-llm raised `Refused`) or
  `truncated` (`max_tokens` / `length`; that response's tool calls don't run). `fallback_without_tools` covers
  `ModelUnavailable` only. Bad tool calls and tool exceptions become error results naming the field or the
  exception type; results are cut to `max_result_chars`. `finalize(messages)` gets the messages after the last
  tool round; with `finalize_sees_reply=True` and `stop="done"` they also end with the model's last reply.
- `_wire.py`: private adapters for the two formats, chosen by `llm.backend.name` (`"anthropic"`: Messages
  `tool_use`/`tool_result` blocks, all results in one user message, `pause_turn` sent back unchanged; any other
  name: chat-completions `tool_calls` and one `tool` message per result). Responses are read as objects or dicts.
  A call without tools keeps the tool definitions with `tool_choice: none` on Anthropic and drops them on OpenAI.
- `tools.py`: `Tool`, `ToolRegistry` (`@tool` builds the schema from type hints and the `Args:` docstring and
  validates arguments against the signature with pydantic; keyword-only `ctx`; `available(ctx)`;
  `add_provider_tool()` for Anthropic server tools, refused by `specs("openai")` and by `Agent` on an
  OpenAI-shaped LLM; `run_approved(pending, ctx=...)`).
- `approvals.py`: `Approvals` (`request()` runs the app's `check`, stores a `Pending` that expires after `ttl_s`
  and calls `notify`; `decide()` claims atomically through the store and runs the action at most once),
  `ApprovalStore` (protocol: `create`, `claim`, `finish`), `Pending`, `Claim`, `MemoryStore`. A guarded tool
  never runs in the loop, and with no gate it refuses. A record a crash leaves in `processing` stays there.
- `mcp.py` (unreleased): `MCPClient`, a standard-library Streamable HTTP MCP client (protocol `2025-06-18`; one
  session shared by all threads, reopened once on HTTP 404; JSON or SSE bodies; redirects not followed, so the
  token stays on the configured host; `post=` replaces the network), and
  `add_mcp_tools(registry, client, allow=...)`, which registers only the allowlisted server tools, each with the
  app's description and with `parameters` rebuilt from structural schema keys, so no server-written text reaches
  the tool list. Tools with a non-identifier property name, a free-text `enum` value, a mismatched `pin`
  (`schema_pin()`) or a write annotation without `action=` are skipped and logged by name. Arguments are checked
  against the rebuilt `properties` and `required` before the server is called.
- `testing.py`: `FakeLLM`, a real naip-llm `LLM` over a scripted backend in either shape, recording each request.

Tracing: one `step` span named `agent` per run (purpose, steps, tool calls, stop) and one naip-obs `tool` span
per call, so each call also produces a `tool` event. The span is named after the tool, or `unknown_tool` when the
model calls a name the run didn't offer, so a generated name never reaches a span or event. A failed call raises `ToolCallFailed` (carrying only the
kind) inside its span, so the `tool` event has `status = "error"` and `error_type = "ToolCallFailed"`. Arguments
and results go on spans only through naip-obs's `input()`/`output()`, which need payload capture. The `approval`
event is in the schema above. Apps keep their stores, transports (Slack buttons, signed links) and executors;
each app's migration is its own PR in that app's repo.

### naip-slack (`packages/naip-slack`)

Slack interactive requests (PRD `docs/prd/146-naip-slack.md`). Deps: `naip-agent-kit>=0.4.0,<0.5`,
`naip-obs>=0.6.0`; extra `starlette`. No other third-party dependency (no `slack_sdk`, no `slack_bolt`): HMAC,
form parsing, HTTP and threads are standard library. `import naip.slack` loads neither naip-agent-kit nor
Starlette nor the `anthropic` SDK, and `naip.slack.approvals` doesn't load `anthropic` (a subprocess test checks
both), so a Slack route imports fast. It reads no environment variables: apps pass the secret, token and ids.

- `signature.py`: `verify_request(signing_secret, headers, body, now=, max_age_s=300)`: `v0=` HMAC-SHA256 over
  `v0:<timestamp>:<body>` with `hmac.compare_digest`, an integer timestamp within the window in either
  direction. A blank secret raises `ValueError`.
- `interactions.py`: `Interaction`, `Reply`, `SlackInteractions` (`on_action`, `register`, `handle`,
  `dispatch`), `start_daemon_thread`. `handle()` order: size (413) → signature (401, body unparsed) → retry
  header (200) → parse (400 if a signed body isn't a payload) → allowed user and team (200, fails closed on a
  raising or empty `allowed_users`) → the handler's request part (`before_ack`, `respond`; 500 if one raises).
  The after-ack part is wrapped and handed to `run_after` by `dispatch()`. A request path over 2.5 s logs a
  warning.
- `confirm.py`: `typed_confirm`, `confirm_button`, `confirm_context`. `views.open` runs on the request with
  `request_timeout_s` (default 2.0, `(0, 2.5]`); the submission's stripped text must equal the registered phrase.
  `private_metadata` carries only the button value and the message to update.
- `approvals.py`: `approval_blocks` (escaped description cut to 3,000 characters; button `value` = `pending.id`)
  and `bind_approvals` (after the ack: `on_decide(approval_id, user_id)`, then `Approvals.decide()`, then one
  `chat.update`; `on_decide` raising means no `decide()`). Only the button `value`, or a typed confirmation's
  `private_metadata`, is read. `typed_only=True` (needs `typed_confirm`) leaves the one-click Approve
  unregistered. A cut never leaves half an HTML entity and keeps a complete one.
- `api.py`: `SlackApi` (protocol, `call(method, payload, timeout=)`), `WebApi` (urllib, default timeout 10 s,
  `repr` without the token), `SlackApiError` (`"<method>: <code>"`, no response body, raised `from None`).
- `starlette.py`: `interactive_endpoint(slack)` reads the body up to `max_body_bytes` on the loop and runs
  `dispatch` through `run_in_threadpool`.
- `testing.py`: `signed_request`, `click_payload`, `typed_submission`, `FakeSlackApi`.

Every app callable (`before_ack`, `respond`, `after_ack`, `run`, `on_decide`, `outcome_text`) and the
`chat.update` call is wrapped: a failure is logged on `naip.slack` as the action id and the exception type, never
its message or a traceback, and nothing reaches `threading.excepthook` or the framework's error handler. Logs
never carry the payload, typed input, user, channel or team ids, whatever `NAIP_CAPTURE_PAYLOADS` says. The
package adds no naip-obs event and no span, so the event schema above is unchanged: decisions emit the kit's
`approval` event. Work after the ack needs the host to give CPU after the response (Cloud Run
`--no-cpu-throttling`); the package can't check that, so each app's deploy does.

### Dependencies between packages

| Package | Imports at runtime |
|---|---|
| naip-obs | naip-config (declared); naip-cost, optional (`try: import`) |
| naip-cost | nothing |
| naip-llm | naip-obs, naip-cost and naip-config (declared dependencies) |
| naip-evals | naip-cost and naip-llm, optional and lazy |
| naip-alerts | naip-config (declared) |
| naip-config | nothing (`settings` extra: `pydantic-settings`) |
| naip-neo4j | naip-config (declared); naip-obs, optional (`try: import`) |
| naip-kg-schema | naip-neo4j (declared; naip-config through it) |
| naip-agent-kit | naip-llm and naip-obs (declared); naip-cost only through naip-llm |
| naip-embeddings | naip-obs, naip-cost and naip-config (declared dependencies) |
| naip-slack | naip-obs and naip-agent-kit (declared; the kit only from `naip.slack.approvals`) |

naip-llm, naip-obs, naip-alerts, naip-neo4j, naip-kg-schema, naip-agent-kit, naip-embeddings and naip-slack declare naip
dependencies, with `>=` lower bounds; the apps require ranges and `uv.lock` pins the exact versions. The `cost` extra on naip-obs and the `llm` extra on
naip-evals are empty markers: the app requires the other package itself.

## How apps consume the packages

Apps require each package they import from PyPI, from a released version up to the next breaking one:

```
naip-obs>=0.6.0,<0.7
```

`release.yml` publishes each new version to PyPI (Trusted Publishing, built from the tag, NP-0017). All five
apps in `releases/consumers.json` moved from tag-archive URLs to these ranges in naip-platform#50, and the
template generates them. An app's `uv.lock` pins the exact version, so changing what an app runs means a
release and the bump PR that moves its range and lock. Propagation refuses a consumer that still has a
naip-platform URL pin rather than skipping it. NP-0003 (tag archives) and NP-0014 (pin every naip dependency)
are superseded.

## Releases

```
merge to main touching packages/naip-*/pyproject.toml
  └─ release.yml
       test:     uv sync --locked; ruff check; pytest      (a red test never tags)
                 scripts/verify.py                         (changelog heading per version, uv.lock, consumers.json)
       release:  scripts/release.py detect-releases        (versions with no <pkg>-v<version> tag on origin)
                 scripts/release.py cut-releases           (lightweight tag + GitHub Release from CHANGELOG.md)
       publish (if anything was tagged, one job per package):
                 uv build from the tag, upload to PyPI with Trusted Publishing (NP-0017)
       propagate (if anything was tagged, after publish, even if an upload failed):
                 propagate-pins.yml mints a GitHub App installation token, then
                 scripts/release.py propagate
                   for each repo in releases/consumers.json that requires the package:
                   clone (fail if it still has a naip-platform URL pin),
                   rewrite the PyPI range to ">=<version>,<next breaking>",
                   uv lock, push chore/bump-<pkg>-<version>, open/update a PR
```

- `release.yml` triggers on any push to `main` that changes a `packages/naip-*/pyproject.toml` (a dependency
  change runs it too but tags nothing while the version is unchanged), and on `workflow_dispatch` with an
  optional dry run. It is serialised by a concurrency group and never moves an existing tag.
- Patch and minor bump PRs (labelled `release`) and the apps' pin-bump PRs merge once they're reviewed and CI is
  green, without Bryan. Majors, first releases, breaking changes and changes to the release tooling stay his
  (NP-0009 as amended, "Who releases" in `docs/RELEASING.md`).
- Release notes are the `## <version>` section of the package's `CHANGELOG.md` (`extract_changelog`). An
  `## Unreleased` heading has to be renamed when the version is bumped: `scripts/verify.py` fails CI and the
  release test job when a package's version has no heading (NP-0012). `cut-releases` itself still falls back to
  a one-line note.
- `scripts/verify.py` (`verify() -> list[str]`, exit 1 on any problem) also checks that `uv.lock` lists every
  `packages/naip-*` member at its `pyproject.toml` version and no removed member, and that
  `releases/consumers.json` loads as `propagate` loads it, with no repo listed twice, and that every `naip-*`
  requirement of a package names a workspace package (a misspelt one would resolve to whatever PyPI has). It is
  standard library only and reuses `release.py`'s parsers.
- `releases/consumers.json` is the allowlist of downstream repos and the `pyproject.toml` to edit in each:
  companion (`api/pyproject.toml`), workgraph, chief-of-staff, n886b-digital-twin, swon, naip-invest. A repo not
  listed is never cloned.
- `propagate-pins.yml` mints a short-lived GitHub App installation token from `NAIP_APP_ID` and
  `NAIP_APP_PRIVATE_KEY` (`actions/create-github-app-token`, pinned by SHA). The token is scoped to the
  repos in `releases/consumers.json`, with contents write and pull requests write, and is revoked when
  the job ends. Without either secret it logs a notice and succeeds, so tagging still completes.
- The template's pins in `copier.yml` (`naip_obs`, `naip_cost`, ...) are not touched by either workflow; they are
  bumped by hand with the README tables and `docs/RELEASING.md` (CLAUDE.md lists every place).
- `tests/test_release.py` covers `scripts/release.py` (range rewriting, refusing URL pins, detection, changelog extraction, tagging
  idempotence, and the installation-token askpass); `tests/test_verify.py` covers each `scripts/verify.py`
  failure and runs it on this checkout; `tests/test_workflows.py` checks that `release.yml` and
  `propagate-pins.yml` pass GitHub's validation rules, that the app token's repository list matches
  `consumers.json`, and runs `uptime.yml`'s shell against a fake curl. `tests/test_uptime.py` covers
  `scripts/uptime.py` with fake HTTP, and checks that its checks and event attributes equal `uptime.yml`'s.

## The app template

`copier.yml` (`_subdirectory: template`) asks for the app name/slug/package, `kind` (`work`: Anthropic directly;
`personal`: OpenRouter, so naip-llm gets the `openai` extra), `llm_model`, `deploy` (`cloudrun` or `none`), GCP
project and region, `op_vault` (the 1Password vault in `.env.op`'s references; default `VAULT`, a placeholder
the generated README flags), `evals` and `alerts`, and three optional packages, all off by default: `embeddings`
(naip-embeddings with the `openai` extra), `kg_schema` (naip-kg-schema) and `agent` (naip-agent-kit). Hidden
answers `naip_obs` ... `naip_config`, `naip_embeddings`, `naip_kg_schema` and `naip_agent_kit` hold the current
versions; `pyproject.toml.jinja` turns each into a PyPI range with the same rule as `release.py`'s
`version_range()`.

A generated app (`requires-python >= 3.13`, its own `exclude-newer = "7 days"` with every naip package it
installs exempted through `exclude-newer-package`, so a release locks the same day) gets:

- `src/<package>/settings.py`: `Settings(BaseAppSettings)` from naip-config's `settings` extra
  (`APP_ENV`, `LOG_LEVEL`; the app adds its own fields), `get_settings = settings_for(Settings)`, and
  `service_name()` (`K_SERVICE`, else the slug). naip-config is required next to the other naip packages.
- `src/<package>/app.py`: FastAPI with `/ping`, `/health` and an example `/ask` that calls `LLM.from_env()` inside a
  `RunContext`, wrapped in `RequestEvents`; `get_settings()` and `obs.configure()` in the lifespan. `/health`
  returns `{"status", "checks": {"settings": bool, "llm": bool}, "llm_backend"}`, and a 503 when a check fails;
  never a value or an exception message.
- `src/<package>/jobs.py`: `python -m <package>.jobs <name>`; each job runs in a `RunContext` and, with
  `alerts`, a heartbeat and a critical page on failure.
- With `embeddings`: `src/<package>/embeddings.py`, `embedder()` from `Embedder.from_env()` with a
  `MemoryCache(maxsize=1_000)` when `NAIP_EMBED_CACHE` is `memory` (the package default of 10,000 vectors is about
  490 MB on 0.1.0), and `embed_texts()`. With `kg_schema`: `src/<package>/schema.py`, an example `SCHEMA` for
  `python -m naip.kg_schema plan|apply --schema <package>.schema:SCHEMA` (plus a 1536-dimension `VectorIndex`
  when `embeddings` is on), and `naip-neo4j` in the cooldown exemptions too. With `agent`: `src/<package>/agent.py`,
  a `ToolRegistry` with one example tool and `run(question)` on the app's `llm()`. Each adds its block to
  `.env.example` (`NAIP_EMBED_*` and `OPENAI_API_KEY`; `NEO4J_*`), README and CLAUDE.md. `infra/setup.sh` still
  passes only the model key; the README tells the owner to add the others.
- `tests/test_app.py`, and `tests/test_evals.py` when `evals` is on (naip-evals in the dev group);
  `tests/test_embeddings.py` (`FakeProvider`), `tests/test_schema.py` and `tests/test_agent.py` (`FakeLLM`) with
  their options.
- `.github/workflows/ci.yml` (lint, then `coverage run -m pytest` and `coverage report --fail-under=70`, with
  `coverage` in the dev group and `[tool.coverage.run] source = ["src"]`) and `secrets.yml` (gitleaks, the same
  pinned action as this repo's); with `deploy == cloudrun`, `deploy.yml` (a `test` job with `contents: read`
  only, then a `deploy` job, the only one with `id-token: write`: a keyless Workload Identity Federation login,
  image build and push to Artifact Registry, `gcloud run deploy` and `gcloud run jobs update`) and
  `infra/setup.sh` for the one-time GCP setup. The provider's condition admits only the app repo's
  `deploy.yml` runs on `main` (`repository_id`, `repository`, `ref` and `workflow_ref`). When the provider
  already exists, setup.sh replaces only the app's clause through `infra/wif_condition.py` and keeps the other
  repos' clauses, and stops without a change if a clause doesn't pin `assertion.repository` to one other repo
  or names the app's repo in a string (a whole name: `bnairn/app-two` doesn't name `bnairn/app`). The
  provider maps `attribute.workflow_ref=assertion.workflow_ref` (setup.sh adds it to an existing provider's
  mapping, keeping the others), and the deployer's `roles/iam.workloadIdentityUser` binding is on
  `attribute.workflow_ref/<repo>/.github/workflows/deploy.yml@refs/heads/main`, not on the repository, so another
  provider in the shared `github` pool with a looser condition can't mint the deployer's token. setup.sh removes
  the repository-wide binding earlier versions made, and stops if it cannot read the deployer's IAM policy.
- `Dockerfile`, `.env.example`, `README.md`, `CLAUDE.md`, `.copier-answers.yml`.
- `.env.op`: the keys of `.env.example`, each secret as `op://<op_vault>/<slug>/<VAR>`. `ARCHITECTURE.md` (a
  skeleton: modules, naip packages, data flow, deploy, tests) and `decisions/0001-template.md` (the template
  commit and the answers). Copier's `_skip_if_exists` keeps `copier update` off these three once they exist.
- `uv.lock`: copier's `_tasks` runs `uv lock` in the new app after `copy` and `update`. The generated CI,
  deploy and Dockerfile (`ghcr.io/astral-sh/uv:0.13.10`, `uv sync --locked --no-dev --no-editable`) install
  from it with `--locked`, so a missing or stale lock fails the build (H3, #20).

`tests/test_template.py` renders the Python files of `src/` and `tests/` with Jinja for both `kind`s, checks
that they compile, and imports the rendered `settings.py` and builds its settings with no `.env` file. It also
renders `pyproject.toml` and checks the naip ranges, the cooldown exemptions, and that `copier.yml`'s versions
equal the workspace's. For each of the 8 combinations of `embeddings`, `kg_schema` and `agent` (work), plus
personal with all three, it renders the whole app as copier would (file names included) and runs the generated
app's `ruff check` and its tests under coverage with the 70% gate in a subprocess against this workspace's
packages (hence `fastapi` and `httpx` in the root dev group). Four more renders (both `kind`s, both `deploy`s)
check the standard files: `ARCHITECTURE.md` and `0001` without blank lines inside tables (copier doesn't trim
block tags), `.env.op` with the same keys as `.env.example` and only `op://` refs or empty values for secrets,
`/health`, the coverage gate and the pinned gitleaks action. Nothing in this repo runs a whole `copier copy` (`uv lock` needs PyPI); the generated
app's own CI covers that. For `deploy == cloudrun` it checks that the rendered `deploy.yml` grants no `id-token`
at workflow level and that no job running `uv`, `ruff` or `pytest` holds it, unit-tests `infra/wif_condition.py`
(kept, replaced and refused clauses, whole-name repo matching, and the attribute mapping it adds or refuses), and
runs the rendered `infra/setup.sh` against fake `gcloud`, `gh` and `git` for a new provider, an existing one with
another repo's clause, a current one, one it must refuse, an existing app moved from the repository binding to the
workflow binding, a failed read of the deployer's IAM policy, and a mapping it must refuse.

## Dashboards and uptime

- `dashboards/build.py` writes `dashboards/naip-ecosystem.json`, `dashboards/naip-overview.json` and
  `dashboards/naip-workload.json` from LogQL over the events above (datasource `grafanacloud-logs`, selector
  `{service_namespace="naip"}`). The workload list is hard-coded: `ari`, `chief-of-staff`, `workgraph`,
  `n886b-twin`, `naip-invest`, `naip-control`, `swon`. The ecosystem board is the one-screen view (runs,
  failures by component, last successful run per job, LLM spend, kill-switch and alert events). Trace-id
  columns link to Langfuse. `dashboards/alerts.py` writes `dashboards/alerts.json`: paper and live rule
  sets, each with one missed-run rule per naip-invest job (`plan`, `plan-core`, `watch`, `report`) and
  one failed-run rule, querying `run` events (`workload=naip-invest`, `environment=paper` or
  `environment=live`). The live set is committed paused behind `LIVE_ALERTS_PAUSED`. Missed-run rules
  alert on no data. Mute timings keep pages on Monday–Friday in America/New_York after each job's grace
  window. Two notification routes match those two environments. `--apply`
  uploads the dashboards and provisions the alerts with `GRAFANA_URL` and `GRAFANA_SA_TOKEN`, loaded from
  `.env.op` (1Password references only); the JSON files are committed. `--apply` reuses an existing ntfy
  contact point, or creates one from `NAIP_ALERT_NTFY_URL` / `NAIP_ALERT_NTFY_TOKEN`. After a merge to
  `main` that changes `dashboards/`, `.github/workflows/grafana-apply.yml` runs that apply with the
  `grafana-apply` environment secrets, then reads back the five live rules. Missing secrets skip the job.
  Import, the one-time service-account grant, and apply steps: [dashboards/README.md](dashboards/README.md).
  NP-0020.
- Uptime checks five endpoints (Ari's `/health`, the chief-of-staff service's `/ping`, workgraph-mcp's
  `/mcp`, which should answer 401, the naip-invest paper service's `/ping`, and twin-mcp's `/health` as
  workload `n886b-twin`) and posts one `uptime` event per check to Grafana Cloud's OTLP logs gateway. Every
  dashboard workload has a check except `naip-control` and `swon`, which have no HTTP endpoint (swon is a
  poller on a VPS with its own dead-man heartbeat); `tests/test_uptime.py` keeps that list explicit. twin-mcp
  scales to zero, so a cold start can fail a probe; it's an on-demand workload, so alerting doesn't page on
  a failed probe there. Two copies of the same checks send them (NP-0015):
  - `scripts/uptime.py` (standard library only) from a systemd timer on the naip-agents VM every 5 minutes,
    `source = "vm"`. `deploy/vm/` has the units and Bryan's install steps; the token comes from 1Password via
    `op run`. Without `NAIP_EVENTS_TOKEN` it exits 2 and sends nothing; `--dry-run` probes without sending.
    After a successful push it pings `NAIP_HEARTBEAT_URL_UPTIME` with naip-alerts' `HeartbeatClient` (the
    unit adds the package with `uv run --with`), so a check outside the VM alerts when the probe goes quiet.
    Unset is a no-op.
  - `.github/workflows/uptime.yml` on a `*/15` cron and on dispatch, `source = "github"`, as a backstop: GitHub
    ran that cron 4 times in 45 hours (#14). Without `NAIP_EVENTS_TOKEN` it skips.
- naip-control's `tools/outcomes.py` reads `run`, `http`, `llm`, `uptime` and `eval` events from the same Loki
  datasource for the H14–H16 outcome standards.

## CI

| Workflow | Trigger | What |
|---|---|---|
| `ci.yml` | push to `main`, pull requests | `uv sync --locked`, `ruff check .`, `pytest -q` under `coverage` (fails below 70% of `packages/` and `scripts/`, tests omitted; modules no test imports count as 0%), `scripts/verify.py` |
| `release.yml` | push to `main` touching a package `pyproject.toml`; dispatch | tests and verify, tag, GitHub Release, PyPI upload, pin propagation |
| `propagate-pins.yml` | called by `release.yml`; dispatch | downstream pin PRs |
| `uptime.yml` | every 15 minutes (best-effort: GitHub runs it far less often); dispatch | backstop endpoint checks as `uptime` events |
| `grafana-apply.yml` | push to `main` touching `dashboards/**` or this workflow; dispatch from `main` | regenerate check, `build.py --apply`, live-rule pause read-back; skips when Grafana secrets are unset |
| `secrets.yml` | every push and pull request; dispatch | gitleaks over the new commits (a push's commits, or a PR's); a manual run scans the whole history |

All third-party actions are pinned to commit SHAs. Tests use fakes; nothing calls a model or the network.

## Not in this repo

- The apps themselves, their deploys and their secrets.
- Grafana Cloud, Langfuse and their retention (Grafana's free tier keeps 14 days, per the dashboard text).
- The original platform plan and PRDs (`AI-PLATFORM-COMPONENT-PLAN.md`, `platform-prds/`): private, not in
  this repo. New packages are specified in issues instead (naip-config #32, naip-neo4j #33).
- The apps' move onto naip-neo4j: one PR per app in its own repo, filed separately (#33). The same for
  naip-embeddings (#68).
- The apps' move onto naip-kg-schema (their schema files, baselines and startup hooks): one issue per app in its
  own repo (#69 rollout steps 2-4).
- The apps' move onto naip-agent-kit: one `needs-approval` issue and PR per app in its own repo (#72).
- The apps' move onto naip-slack: one issue and PR per app in its own repo, after the release (#146 rollout
  steps 2-3).
