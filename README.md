# naip-platform

Shared, versioned building blocks for Nairn AI Projects (`naip`), one `uv` workspace with independently
versioned packages. New packages are specified in issues labelled `enhancement`.

| Package | What | Version |
|---|---|---|
| [`naip-obs`](packages/naip-obs) | Structured logs, OpenTelemetry traces, LLM spans with tokens and cost; Langfuse via OTLP | 0.8.0 |
| [`naip-cost`](packages/naip-cost) | The one dated price table, usage normalisation, cost ledger with attribution, budget guard | 0.3.2 |
| [`naip-llm`](packages/naip-llm) | One client for every app: Anthropic or OpenRouter/OpenAI, fallbacks, guardrails, cost | 0.4.0 |
| [`naip-evals`](packages/naip-evals) | CI regression checks: prompt cache, routing, cost, latency, tools, output | 0.1.1 |
| [`naip-alerts`](packages/naip-alerts) | ntfy and Slack pages, quiet hours, JSONL history, dead-man's-switch heartbeats | 0.3.0 |
| [`naip-config`](packages/naip-config) | Typed environment readers, one error for every missing variable, redaction, the canonical variable names; pydantic-settings blocks for apps | 0.2.0 |
| [`naip-neo4j`](packages/naip-neo4j) | One Neo4j driver wrapper, sync and async: Aura-safe defaults, bounded retries, `read`/`write`/`batch`, JSON-safe values | 0.1.1 |
| [`naip-kg-schema`](packages/naip-kg-schema) | Neo4j schema as code: declared constraints and indexes with drift checks and a duplicate preflight, versioned migrations recorded in the graph, a CLI | 0.1.0 |
| [`naip-agent-kit`](packages/naip-agent-kit) | One tool loop on naip-llm for both backends, a tool registry with argument validation, an approval gate that fails closed | 0.4.0 |
| [`naip-embeddings`](packages/naip-embeddings) | One embedding client: OpenAI (or compatible) and Voyage, batching, truncation, failure isolation, a text-free cache, cost as `llm` events | 0.2.0 |
| [`naip-slack`](packages/naip-slack) | Slack interactive requests: a signature and allowed-user check, work before and after the ack, typed confirmations, Approve/Reject bound to naip-agent-kit's `Approvals` | 0.2.0 |

## Install in an app

The packages are on PyPI ([NP-0017](decisions/NP-0017-publish-to-pypi.md)). Require each one up to its next
breaking version; `uv.lock` pins the exact one. Install naip-cost alongside naip-obs to get cost on LLM spans,
and naip-agent-kit in an app that runs a model-driven tool loop:

```
naip-obs>=0.8.0,<0.9
naip-cost>=0.3.2,<0.4
naip-agent-kit>=0.4.0,<0.5
naip-kg-schema>=0.1.0,<0.2   # only in an app that owns a Neo4j schema
naip-embeddings[openai]>=0.2.0,<0.3   # only in an app that embeds text ([voyage] for Voyage)
naip-slack[starlette]>=0.2.0,<0.3     # only in an app that takes Slack button clicks
```

With uv's `exclude-newer` cooldown (NP-0004), exempt the naip packages so a release locks the same day:
`[tool.uv] exclude-newer-package = { naip-obs = false, naip-cost = false, ... }`, one entry per naip package
the app installs, directly or not. Apps in `releases/consumers.json` get a PR moving these ranges on each release.

## naip-obs in 30 seconds

```python
from naip.obs import configure, RunContext, llm, tool

configure(service="my-app")                 # JSON logs in the cloud; tracing if a sink is configured
with RunContext("nightly-job", user="bryan") as run:
    with tool("fetch", items=12):
        ...
    with llm("claude-opus-5-5", purpose="summarise") as call:
        resp = client.messages.create(...)
        call.record_usage(resp.usage)       # tokens + cost on the span
```

Environment: `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` turn on the Langfuse sink
(`NAIP_TRACE_SINK` = `none|stdout|otlp|langfuse` overrides). **Prompt and response text are never captured
unless `NAIP_CAPTURE_PAYLOADS=true`.** `NAIP_FLUSH_ON_RUN_END=true` flushes at the end of each run (default
on in Cloud Run jobs). Prices come from naip-cost (`naip/cost/pricing.py`, dated).

## naip-cost in 30 seconds

```python
from naip.cost import compute_cost, Ledger, BudgetExceeded

compute_cost("claude-opus-5-5", resp.usage)                 # USD, cache tiers included
ledger = Ledger(app="chief-of-staff")                       # or Ledger(sink="jsonl", path="costs.jsonl")
ledger.record("claude-opus-5-5", resp.usage, feature="chat", user="bryan")
ledger.summary(group_by=["feature"])
with ledger.budget(daily_usd=10, on_soft=warn):             # BudgetExceeded at the cap
    resp = client.messages.create(...)
```

The ledger and its budget are per process: each instance enforces its own cap. There is no shared (Postgres)
sink until an app needs one ([NP-0018](decisions/NP-0018-no-neo4j-trace-sink-no-postgres-ledger.md)).

## Develop

```bash
export UV_PROJECT_ENVIRONMENT=~/.venvs/naip-platform   # keep the venv outside iCloud (see below)
uv sync --locked && uv run --locked ruff check . && uv run --locked pytest
uv run --locked python scripts/verify.py
```

CI runs the same `--locked` commands, so it fails when `uv.lock` is out of date. After changing a
package's dependencies or version, run `uv lock` and commit `uv.lock`. `scripts/verify.py` fails when a
package version has no `## <version>` heading in its `CHANGELOG.md`, when `uv.lock` disagrees with a
package's version, or when `releases/consumers.json` is malformed or lists a repo twice.

macOS + iCloud Drive: iCloud marks files in `.venv` as hidden and Python 3.13 skips hidden `.pth` files, so the
editable install isn't importable. Fix with `chflags nohidden .venv/lib/python*/site-packages/*.pth`, or keep the
environment outside iCloud (`UV_PROJECT_ENVIRONMENT=~/.venvs/naip-platform`).

## Dashboards

`dashboards/build.py` builds the Grafana Cloud dashboards from naip-obs events (dashboards as code):
**naip: ecosystem** (one screen: runs per workload, failures by component, last successful run per job
with stale in red, LLM spend, kill-switch and alert events), **naip: overview** (all workloads: uptime,
cost, runs, failures, latency) and **naip: workload detail** (one workload: cost by model and purpose,
jobs, LLM calls, routes, recent runs and errors, with links to the trace in Langfuse). Import steps and
the API upload (`GRAFANA_URL` and a `GRAFANA_SA_TOKEN` from the environment, never
committed) are in [dashboards/README.md](dashboards/README.md). The same `--apply` provisions Grafana
alert rules that page ntfy when a naip-invest paper or live job (`plan`, `plan-core`, `watch`, `report`) is
missed or fails. Live rules are committed paused behind `LIVE_ALERTS_PAUSED`.
After a merge to `main`, `.github/workflows/grafana-apply.yml` applies them when the `grafana-apply`
environment secrets `GRAFANA_URL` and `GRAFANA_SA_TOKEN` are set, and skips with a notice when they are not.
Bryan's one-time Grafana service-account steps are in [dashboards/README.md](dashboards/README.md).
`op run --env-file .env.op -- uv run python dashboards/build.py --apply` is the manual upload (`.env.op` holds
1Password references for `GRAFANA_URL` and `GRAFANA_SA_TOKEN` in Bryan's vault). `scripts/uptime.py` checks each workload's endpoint (all but swon and naip-control, which have none) every 5 minutes from a systemd timer
on the naip-agents VM (install steps in [deploy/vm/](deploy/vm/README.md)) and sends the result as an `uptime`
event. `.github/workflows/uptime.yml` runs the same checks on GitHub's best-effort 15-minute cron as a backstop.

## naip-llm: one way to call a model

```python
from naip.llm import LLM
llm = LLM.from_env()                                    # backend/model/fallbacks/effort from env
r = llm.call("summarise", prompt="...", max_tokens=2000)
r = llm.call("extract", messages=[...], output=MyPydanticModel)   # r.parsed is validated
s = llm.stream("chat", messages=history)                # for delta in s: ...; then s.result
r = llm.call("agent turn", messages=msgs, tools=TOOLS)  # one tool-loop turn; r.response, r.stop_reason
```

| Env | Meaning |
|---|---|
| `NAIP_LLM_BACKEND` | `anthropic` (default, direct) · `openrouter` · `openai` · `ollama` |
| `NAIP_LLM_MODEL` | default model (`claude-opus-5-5` on anthropic; required otherwise) |
| `NAIP_LLM_FALLBACK_MODELS` | comma list, tried in order on overload/rate limit/network errors and refusals |
| `NAIP_LLM_EFFORT` | default effort (`low`…`max`) |
| `NAIP_LLM_TIMEOUT`, `NAIP_LLM_MAX_RETRIES` | SDK timeout (s) and retries before falling back |
| `ANTHROPIC_API_KEY` / `OPENROUTER_API_KEY` | provider credentials |

Policy: work apps call Anthropic directly; personal apps and non-Anthropic models use OpenRouter with a
per-app key that has its own spending limit. Errors: `TruncatedResponse`, `Refused`, `InvalidOutput`,
`ModelUnavailable` (all `LLMError`); `naip.cost.BudgetExceeded` when a budget guard is set.

Install in an app from PyPI (the runtime packages, and naip-evals in the dev group):

```
naip-obs>=0.8.0,<0.9
naip-cost>=0.3.2,<0.4
naip-llm>=0.4.0,<0.5
naip-evals>=0.1.1,<0.2
naip-alerts>=0.3.0,<0.4
naip-config[settings]>=0.2.0,<0.3
naip-neo4j>=0.1.1,<0.2
naip-kg-schema>=0.1.0,<0.2
naip-agent-kit>=0.4.0,<0.5
naip-embeddings[openai]>=0.2.0,<0.3
naip-slack[starlette]>=0.2.0,<0.3
```

List only what the app imports: PyPI brings in the naip packages these depend on (naip-config, for most).

## naip-agent-kit: one tool loop and an approval gate

```python
from naip.agent_kit import Agent, Approvals, ToolRegistry
from naip.llm import LLM

tools = ToolRegistry()

@tools.tool                                          # schema from type hints and the Args: docstring
def search_work(query: str) -> str: ...

@tools.tool(action="slack.dm")                       # guarded: queued for approval, never run by the loop
def send_dm(name: str, text: str) -> str: ...

approvals = Approvals(store, notify=push, guarded={"slack.dm"})
agent = Agent(LLM.from_env(), tools, approvals=approvals)
result = agent.run(messages, system=system)          # or agent.stream(...): tool events, text, Done
approvals.decide(approval_id, "approve", run=tools.run_approved)   # after the app authenticates the click
```

The same loop runs on the Anthropic and OpenAI-compatible backends. Tool errors reach the model as field names
or an exception type, never values or exception text; refusals and truncation end the run with a `stop`
reason. The app keeps its store, its transport (buttons, links) and its executors. `FakeLLM` in
`naip.agent_kit.testing` scripts either backend's responses for offline tests. Details:
[`packages/naip-agent-kit`](packages/naip-agent-kit).

## naip-slack: Slack clicks an app can trust

```python
from naip.slack import SlackInteractions, WebApi, typed_confirm
from naip.slack.approvals import approval_blocks, bind_approvals
from naip.slack.starlette import interactive_endpoint

slack = SlackInteractions(signing_secret=secret, allowed_users={bryan_id}, api=WebApi(bot_token))
bind_approvals(slack, approvals, run=execute, on_decide=store.save_decider)   # approval_blocks(p) in notify
slack.on_action("stop", before_ack=set_stop_flag, after_ack=finish_stop)
typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="Type RESUME to resume.", run=resume)
app.add_route("/slack/interactive", interactive_endpoint(slack), methods=["POST"])
```

Every request is checked for size, Slack's signature and timestamp (401 before the body is parsed), retries and
the allowed user before any handler runs. A click carries only the approval id; the stored payload runs.
`verify_request()` checks another Slack route on its own. Work after the ack needs CPU after the response (on
Cloud Run, `--no-cpu-throttling`). Logs carry action ids and exception types only. Details:
[`packages/naip-slack`](packages/naip-slack).

## naip-neo4j: one Neo4j client

```python
from naip.neo4j import get_client, jsonable

client = get_client()                    # NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD, NEO4J_DATABASE
rows = client.read("MATCH (p:Person {id: $id}) RETURN p", id="a1")
client.batch("UNWIND $rows AS row MERGE (p:Person {id: row.id})", people)   # one transaction per 1,000 rows
json.dumps(jsonable(rows))
```

`AsyncNeo4j` has the same settings and defaults. Plain `session.run` code goes through `run_retryable(fn)`,
which retries only on `SessionExpired`, `ServiceUnavailable` and `TransientError`. Details:
[`packages/naip-neo4j`](packages/naip-neo4j).

## naip-kg-schema: Neo4j schema as code

```python
from naip.kg_schema import Schema, UniqueConstraint, VectorIndex, apply

SCHEMA = Schema([
    UniqueConstraint("note_id_unique", "Note", ("id",)),
    VectorIndex("note_embedding", "Note", "embedding", dimensions=settings.embedding_dimensions),
])
apply(get_client(), SCHEMA)     # creates what's missing; never drops; preflights new constraints for duplicates
```

`plan()` reports declared objects that are missing or differ from the live ones (a vector index's dimension, a
property list). `python -m naip.kg_schema migrate --migrations schema/` runs versioned `.cypher` migrations once
each and records them as `NaipSchemaMigration` nodes; `status` and `plan` exit 1 when something is pending or
has drifted. Details: [`packages/naip-kg-schema`](packages/naip-kg-schema).

## naip-embeddings: one embedding client

```python
from naip.embeddings import Embedder

emb = Embedder.from_env()          # NAIP_EMBED_PROVIDER, NAIP_EMBED_MODEL, NAIP_EMBED_DIMENSIONS, NAIP_EMBED_BASE_URL, NAIP_EMBED_CACHE
res = emb.embed(texts, skip_failures=True)   # res.vectors in input order, None where an input failed
qvec = emb.embed_query("what did we decide?")

from naip.embeddings import search  # asearch() with an async driver
hits = search(driver, "memory_embedding", "what did we decide?", embedder=emb, k=5, match={"user_id": uid})
```

Batches under the provider's limits, truncates to the model's token limit, caches vectors under a hash (never
the text), and emits one `llm` event per request with cost from naip-cost. Input text never reaches spans,
events or logs, even with `NAIP_CAPTURE_PAYLOADS=true`. `search()` runs a Neo4j vector-index query with
over-fetch, filtering and an app-supplied rescore. Details: [`packages/naip-embeddings`](packages/naip-embeddings).

## naip-evals: CI gates with no API spend

```python
from naip.evals import EvalCase, EvalSuite, Contains, HasCacheControl, MaxCostUsd

report = EvalSuite([
    EvalCase("cache", input=payload, target=send, checks=[HasCacheControl(cache_type="ephemeral")]),
    EvalCase("budget", input=payload, target=send, checks=[MaxCostUsd(0.05), Contains("ok")]),
]).run()
report.assert_passed()       # AssertionError prints a markdown report; pytest goes red
```

`RecordingClient` stands in for the provider SDK so a test can assert that `cache_control` blocks survived
the request (the companion#133 regression) without calling a model. Details: [`packages/naip-evals`](packages/naip-evals).

## naip-alerts: pages and a dead-man's switch

```python
from naip.alerts import AlertManager, HeartbeatClient, Severity

alerts = AlertManager.from_env()                 # ntfy, Slack, quiet hours, JSONL — from the environment
alerts.send("disk", title="Disk almost full", severity=Severity.WARNING)

with HeartbeatClient.from_env().track():         # no-op until NAIP_HEARTBEAT_URL is set
    run_nightly()
```

`content_free` defaults on, so the message body is not sent and is not written to history. Quiet hours
(`NAIP_ALERT_QUIET_HOURS=22-7`, `NAIP_ALERT_TZ=America/Los_Angeles`) hold non-critical alerts; critical
still pages. `NAIP_ALERT_HISTORY_PATH` is append-only JSONL, so the log and the cooldown survive a
container restart. A heartbeat endpoint that is down logs a warning and does not fail the job.
`NtfyChannel` can send ntfy Click and Actions headers (`click=` / `actions=` on the channel, the alert,
or `send()`) when `content_free` is off. Details: [`packages/naip-alerts`](packages/naip-alerts).

## New app from the template

```bash
uvx copier copy --trust gh:bnairn/naip-platform my-app     # answers: name, work/personal, model, deploy
cd my-app && uv sync --locked && uv run pytest -q   # copier ran `uv lock`; commit uv.lock with the app
```

You get a FastAPI service and a scheduled job, already wired to naip-obs (logs, traces, dashboard events),
naip-cost and naip-llm (work apps: Anthropic directly; personal apps: OpenRouter), naip-evals regression
gates in CI, naip-alerts (a failure page and a dead-man's-switch heartbeat on the job), and, for Cloud Run,
keyless deploy-on-merge plus `infra/setup.sh` for the one-time setup. Three questions, all off by default, add
naip-embeddings ("uses embeddings?": `embeddings.py` with a bounded cache), naip-kg-schema ("Neo4j schema?":
`schema.py` with the declared constraints and indexes) and naip-agent-kit ("agent loop?": `agent.py`, a tool
loop on the app's model client), each with an offline test. Every app also starts with a `GET /health` of
content-free checks, `ARCHITECTURE.md`, `decisions/0001-template.md`, a `.env.op` of 1Password `op://`
references (the `op_vault` answer; the placeholder `VAULT` is flagged in its README), CI that fails below 70%
coverage, and a gitleaks secret scan. `uvx copier update --trust` inside an app pulls later template changes;
it leaves `ARCHITECTURE.md`, `decisions/0001-template.md` and `.env.op` alone once they exist.

## Releasing

Merging a package version bump to `main` tags `<pkg>-v<version>`, publishes a GitHub Release from that
package's changelog, uploads it to PyPI, and opens a PR on each downstream app that moves its version range. Propagation mints a short-lived
GitHub App token from `NAIP_APP_ID` and `NAIP_APP_PRIVATE_KEY`; until both are set, tagging still runs
and the pin job logs a notice and skips.
Details: [docs/RELEASING.md](docs/RELEASING.md).
