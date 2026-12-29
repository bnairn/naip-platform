# Grafana dashboards

`build.py` writes three dashboards from naip-obs events in Grafana Cloud Logs (Loki):

| File | Title | What it shows |
|---|---|---|
| `naip-ecosystem.json` | naip: ecosystem | One screen for every workload: runs, failures by component, last successful run per job (stale = red), LLM spend, kill-switch and alert events |
| `naip-overview.json` | naip: overview | All workloads: cost, runs, failures, requests, latency, uptime |
| `naip-workload.json` | naip: workload detail | One workload: cost by model and purpose, jobs, LLM calls, routes, recent runs |

Workloads (the event `workload` label): `ari` (companion), `chief-of-staff`, `workgraph`, `n886b-twin`,
`naip-invest`, `naip-control`, `swon`.

Regenerate the JSON after any change to `build.py`:

```bash
python3 dashboards/build.py
```

The committed JSON is what Grafana imports. Do not put tokens, private hostnames or personal data in
`build.py` or the JSON.

## Import by hand

1. Open Grafana Cloud → Dashboards → New → Import.
2. Upload `dashboards/naip-ecosystem.json` (or paste its contents).
3. Map the Loki datasource to the Grafana Cloud Logs datasource (`grafanacloud-logs` if that is its uid).
4. Save. Repeat for `naip-overview.json` and `naip-workload.json` if they are not already there.

The ecosystem board needs events in Loki (`NAIP_EVENTS_ENDPOINT` and `NAIP_EVENTS_TOKEN` on each app).
`llm` events carry `cost_usd` after `record_usage()`. `run` events carry `duration_s`; `ts` (unix seconds)
is added by naip-obs so "hours since last successful run" can unwrap it. Until apps emit `ts`, the
"Last successful run per job" table still works from the log timestamps.

Kill-switch and alert panels read `event="kill"` and `event="alert"`. naip-alerts emits those when
naip-obs events are on: a page tagged `kill-switch` becomes a `kill` event; every other page becomes an
`alert` event. The events carry the alert key, severity, status and tags — never the title or the body.
An app can also call `naip.obs.events.record_kill()` / `record_alert()`.

## Upload with the Grafana API

`--apply` posts each dashboard to `{GRAFANA_URL}/api/dashboards/db`. The token needs the Editor role.
Never commit the token. From this repo, with 1Password references in `.env.op`:

```bash
op run --env-file .env.op -- uv run python dashboards/build.py --apply
```

Or with the two variables already in the environment:

```bash
export GRAFANA_URL="https://<your-stack>.grafana.net"
export GRAFANA_SA_TOKEN="…"          # Editor service-account token; not echoed, not committed
uv run python dashboards/build.py --apply
```

Uploading overwrites UI edits. Change `build.py`, regenerate, then apply.
