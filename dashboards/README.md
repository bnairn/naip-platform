# Grafana dashboards and alerts

`build.py` writes three dashboards from naip-obs events in Grafana Cloud Logs (Loki):

| File | Title | What it shows |
|---|---|---|
| `naip-ecosystem.json` | naip: ecosystem | One screen for every workload: runs, failures by component, last successful run per job (stale = red), LLM spend, kill-switch and alert events |
| `naip-overview.json` | naip: overview | All workloads: cost, runs, failures, requests, latency, uptime |
| `naip-workload.json` | naip: workload detail | One workload: cost by model and purpose, jobs, LLM calls, routes, recent runs |

Workloads (the event `workload` label): `ari` (companion), `chief-of-staff`, `workgraph`, `n886b-twin`,
`naip-invest`, `naip-control`, `swon`.

`alerts.py` writes `alerts.json`: Grafana alert rules that page when a naip-invest paper or live job is
missed or fails. Live rules are committed paused until the live schedulers start. See [Alerts](#alerts) below.

Regenerate the JSON after any change to `build.py` or `alerts.py`:

```bash
python3 dashboards/build.py
```

The committed JSON is what Grafana imports. Do not put tokens, private hostnames or personal data in
`build.py`, `alerts.py` or the JSON.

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

## Apply after a merge

`.github/workflows/grafana-apply.yml` runs `dashboards/build.py --apply` on a push to `main` that
changes `dashboards/**` or the workflow itself, and on `workflow_dispatch` from `main`. It does not
run on `pull_request` or `pull_request_target`. The job checks that the committed dashboard JSON and
`alerts.json` match a fresh `build.py`, applies, then reads back the five live rules and fails if any
pause state disagrees with `LIVE_ALERTS_PAUSED`. While that setting is `True`, an unpaused live rule
fails the job. Unpausing stays a pull request that changes `LIVE_ALERTS_PAUSED`; the workflow only
applies the committed state.

If `GRAFANA_URL` or `GRAFANA_SA_TOKEN` is unset, the job writes a notice and exits 0. It does not
call Grafana. In CI the apply prints each dashboard UID and status, and does not print the Grafana URL.

Re-run only the latest run of this workflow. Re-running an older run applies that older commit and
overwrites Grafana with the older dashboards and alert rules.

### One-time grant (Bryan)

1. In Grafana Cloud, open Administration, then Users and access, then Service accounts. Create
   `naip-platform-apply` with basic role None.
2. Grant Edit, not Admin, on the three naip dashboards (`naip-ecosystem`, `naip-overview`,
   `naip-workload`) and on the `naip-alerts` folder. If `naip-alerts` does not exist yet, create that
   folder first, then grant Edit on it.
3. Assign the fixed role `fixed:alerting.provisioning:writer`.
4. If a later apply returns 403, add the specific missing fixed role named by that error. Do not
   grant org-wide Editor or Admin.
5. Add a token on that service account. Record the expiry. Do not paste the token into the repo,
   an issue, or a pull request.
6. Before this workflow is merged, in GitHub open `bnairn/naip-platform`, then Settings, then
   Environments. Create `grafana-apply` and limit deployment branches to `main`. If the environment
   does not exist, the first run creates it with no branch restriction. Add the environment secrets
   `GRAFANA_URL` (the stack URL,
   `https://<stack>.grafana.net`) and `GRAFANA_SA_TOKEN` (the service-account token). If no ntfy
   contact point exists yet, also add `NAIP_ALERT_NTFY_URL`, and `NAIP_ALERT_NTFY_TOKEN` if that
   topic needs a token. The existing ntfy contact point is reused when Grafana already has one.
   Do not add these as repository secrets.

After the secrets exist, run the workflow once from `main` (Actions, Grafana apply, Run workflow)
or merge a change under `dashboards/`. Confirm the job summary shows all five live rules paused.
If a run must be repeated, re-run only the latest run.

## Upload with the Grafana API

`--apply` posts each dashboard to `{GRAFANA_URL}/api/dashboards/db`, then provisions the alert rules in
`alerts.json`. The service account uses basic role None, Edit on the naip dashboards and the
`naip-alerts` folder, and `fixed:alerting.provisioning:writer`. Never commit the token.
From this repo, with 1Password references in `.env.op`:

```bash
op run --env-file .env.op -- uv run python dashboards/build.py --apply
```

Or with the two variables already in the environment:

```bash
export GRAFANA_URL="https://<your-stack>.grafana.net"
export GRAFANA_SA_TOKEN="…"          # service-account token; not echoed, not committed
uv run python dashboards/build.py --apply
```

Uploading overwrites UI edits. Change `build.py` or `alerts.py`, regenerate, then apply.

## Alerts

Paper and live naip-invest jobs emit a naip-obs `run` event (`workload=naip-invest`, `environment=paper`
or `environment=live`, `name` = `plan` / `plan-core` / `watch` / `report`, `status` = `ok` or `error`).
Cloud Scheduler (America/New_York, Monday–Friday): `plan` 09:45, `plan-core` 14:30, `watch` every 5
minutes 09:00–15:55, `report` 16:15. The same windows apply to both environments.

| Rule | Fires when |
|---|---|
| `naip-invest paper plan missed` | No successful paper `plan` run in the last 15 hours, after 10:15 ET on a weekday |
| `naip-invest paper plan-core missed` | No successful paper `plan-core` run in the last 10 hours, after 15:00 ET on a weekday |
| `naip-invest paper watch missed` | No successful paper `watch` run in the last 15 minutes, 09:15–16:10 ET on a weekday |
| `naip-invest paper report missed` | No successful paper `report` run in the last 9 hours, after 16:45 ET on a weekday |
| `naip-invest paper job failed` | Any of those four paper jobs emitted `status=error` in the last 15 minutes, 09:00–17:00 ET on a weekday |
| `naip-invest live plan missed` | Same window as paper `plan`, for `environment=live`. Committed paused. |
| `naip-invest live plan-core missed` | Same window as paper `plan-core`, for `environment=live`. Committed paused. |
| `naip-invest live watch missed` | Same window as paper `watch`, for `environment=live`. Committed paused. |
| `naip-invest live report missed` | Same window as paper `report`, for `environment=live`. Committed paused. |
| `naip-invest live job failed` | Same window as the paper failed-job rule, for `environment=live`. Committed paused. |

Live rules follow `LIVE_ALERTS_PAUSED` in `dashboards/alerts.py`. The committed value is `True`.
Do not unpause them in the Grafana UI. `--apply` does not send `X-Disable-Provenance`, so provisioned
rules stay locked in the UI and the next apply writes the committed pause state.

Unpause, after the live schedulers exist:

1. Set `LIVE_ALERTS_PAUSED = False`.
2. Run `python dashboards/build.py` and commit the regenerated `alerts.json` if this is a lasting change.
3. Merge that change. The Grafana apply workflow applies it from `main`.
4. Verify each `naip-invest live …` rule is unpaused. The workflow read-back fails if the live
   pause state does not match `LIVE_ALERTS_PAUSED`.

Re-pause on rollback: set `LIVE_ALERTS_PAUSED = True`, regenerate, merge, and confirm the live rules are paused again.

Until the live rules are unpaused, a stopped live job will not page. Applying the paused rules does not page just because live has not run yet.

Missed-run rules treat no data as Alerting. The failed-run rule treats no data as OK (no error events).
Query errors alert on every rule. Mute timings silence ntfy outside those weekday windows; the rules
still evaluate.

Market holidays are not muted. Each job still runs on a weekday holiday and emits `status=ok` after
skipping the closed session, so a job that never starts still pages.

`--apply` looks for an existing Grafana contact point whose name or webhook URL is ntfy and routes
these alerts there. If none exists, set `NAIP_ALERT_NTFY_URL` (topic URL, same name as naip-alerts)
and optionally `NAIP_ALERT_NTFY_TOKEN`, then apply. The apply step appends `?template=grafana` so ntfy
formats the webhook. Do not commit those values. The notification policy keeps any routes already in
Grafana and adds routes for `workload=naip-invest` with `environment=paper` and `environment=live`.
