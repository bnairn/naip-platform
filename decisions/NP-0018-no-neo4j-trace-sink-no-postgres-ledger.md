# NP-0018: No Neo4j trace sink in naip-obs and no Postgres ledger in naip-cost, until a real need appears

**Status:** Accepted (2026-12-15, Bryan on naip-platform#60: "No Neo4j trace sink in naip-obs and no Postgres
ledger in naip-cost unless a real need appears.").

**Context.** The original platform PRDs (private, not in this repo) asked for two things that were never built,
and no record said why:
- naip-obs `trace_sink=neo4j`, writing traces as Neo4j nodes.
- A naip-cost Postgres ledger sink, safe under concurrent callers, for a cross-app cost view.

What exists instead: `NAIP_TRACE_SINK` accepts `none|stdout|otlp|langfuse` (NP-0007 sends traces to Langfuse).
`Ledger` has a `memory` and a `jsonl` sink, and its module docstring already says a shared sink "comes when an
app needs cross-instance budgets". Cost reaches Grafana as `llm` events with `cost_usd` (NP-0007), and Langfuse
holds the traces with their cost.

**Decision.**
- naip-obs has no Neo4j trace sink. Traces go to Langfuse (or `stdout`/`otlp`).
- naip-cost has no Postgres (or other shared) ledger sink. The ledger stays `memory` or `jsonl`, per process.
- Either is built only when a concrete need appears, with its own issue and a new record that supersedes this
  one.

**Reason.**
- Langfuse already has every app's traces in one place, with a UI for them. A second trace store in Neo4j would
  duplicate it, and its schema would have to be kept in step with the span attributes.
- The cross-app cost view already exists: Langfuse per trace, and the `llm` events' `cost_usd` summed on the
  Grafana dashboards. A Postgres sink would need a database to run and pay for, and a concurrency test, for a
  view the apps already have.

**Alternatives.** Build either one now. The Postgres sink is the one with a plausible future use (a budget shared
by every instance of a service); it would need a database (new infrastructure and recurring cost, which
AUTONOMY.md puts with Bryan) and a test that concurrent callers can't overspend the cap.

**Consequences.**
- **Budget guards are per process.** `Ledger.budget()` sums the ledger it was given, so each process (each Cloud
  Run instance, each job execution) enforces its own cap. N instances under a $10 daily cap can spend up to
  N × $10 between them. The `memory` sink starts empty in every new process. The `jsonl` sink keeps history across
  restarts on the same disk, but its lock is a `threading.Lock`, so it is safe across threads in one process,
  not across processes sharing a file.
- An app that needs a hard cap across instances should rely on the provider's spending limit (the OpenRouter
  key limit for personal apps, see `copier.yml`) until a shared sink exists. Needing one is the trigger to
  revisit this record.
- Cost history beyond Grafana's 14-day free-tier retention is in Langfuse (NP-0007).
