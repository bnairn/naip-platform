# NP-0020: Grafana alerts as code for missed or failed naip-invest paper jobs

**Status:** Proposed. **Date:** 2026-12-30.

**Context.** Paper naip-invest jobs (`plan`, `plan-core`, `watch`, `report`) already emit naip-obs `run`
events. Dashboards show last success, but nothing pages when a scheduled run never arrives. Bryan asked
(29 Dec 2026) to page on ntfy when a paper job run is missed, following the same Grafana-as-code path as
the dashboards (NP-0008).

**Decision.**
- `dashboards/alerts.py` defines Grafana-managed alert rules, mute timings, a folder and a notification
  route. `dashboards/build.py` writes `dashboards/alerts.json` and `--apply` provisions them with the same
  `GRAFANA_URL` and `GRAFANA_SA_TOKEN` as the dashboards.
- One rule per job fires when no successful `run` event (`workload=naip-invest`, `environment=paper`,
  `name` = the job, `status=ok`) arrives inside the lookback after the scheduled time plus a grace window.
  Mute timings keep notifications on Monday–Friday in America/New_York, after that grace. A fifth rule
  fires on `status=error` for those four jobs.
- Missed-run rules set `noDataState` and `execErrState` to Alerting, and the LogQL uses `or vector(0)` so
  a zero count is a real sample. The failed-run rule treats no data as OK: no error events means no
  failure.
- `--apply` reuses an existing Grafana contact point whose name or webhook URL is ntfy. If none exists it
  creates `naip-ntfy` from `NAIP_ALERT_NTFY_URL` and optional `NAIP_ALERT_NTFY_TOKEN` (the same names
  naip-alerts reads). Topic URLs and tokens are never committed or printed.
- The notification policy tree is merged, not replaced: other routes stay.

**Reason.** Missed Cloud Run jobs leave no metric to scrape (NP-0007). The events already in Loki are the
source of truth. Grafana mute timings are the supported way to page on trading weekdays only.

**Consequences.**
- Applying dashboards also applies these alerts. The service-account token needs permission to provision
  alerting, which an Editor role may not include.
- Market holidays are not a mute. Each paper job still runs on a weekday holiday and emits `status=ok`
  after skipping the closed session (`docs/heartbeats.md` in naip-invest). A job that fails to start on a
  holiday still pages.
- `watch` is scheduled every 5 minutes from 09:00 to 15:55 America/New_York in naip-invest
  `scripts/deploy/paper.sh`, which is the window these rules use.
- Grafana Cloud file provisioning is not available; apply uses the Alerting Provisioning HTTP API.
