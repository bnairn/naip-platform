# NP-0008: Grafana dashboards as code; uptime checks as events from GitHub Actions

> 2026-12-14: the uptime part is amended by [NP-0015](NP-0015-uptime-probe-on-agents-vm.md). The checks run from
> the naip-agents VM every 5 minutes, and `uptime.yml` is the backstop.

**Status:** Accepted. **Date:** 2026-12-11 (6c80a38, "Grafana dashboards as code, and 15-minute uptime checks as
events"). n886b-twin was added to the workload list on 2026-12-13 (5aa64ac, d5547b5), and swon on 2026-12-14 (#28).
The one-screen **naip: ecosystem** dashboard, and `naip-invest` / `naip-control` on the workload list, were added
on 2026-12-29. Grafana alert rules for naip-invest paper jobs, applied by the same `--apply`, are
[NP-0020](NP-0020-naip-invest-job-alerts.md).

**Decision.**
- `dashboards/build.py` generates the dashboards ("naip: ecosystem", "naip: overview", "naip: workload detail")
  as JSON from Python, from LogQL over the naip-obs events. The generated JSON is committed; `--apply` uploads
  it with `GRAFANA_URL` and `GRAFANA_SA_TOKEN`. The workload list is a constant in the script. Import steps
  are in `dashboards/README.md`.
- `.github/workflows/uptime.yml` checks each workload's public endpoint on a 15-minute cron and posts the result
  as an `uptime` event to the same Grafana Cloud OTLP endpoint, so uptime sits on the same dashboards.

**Reason.** The commit message names the choice but gives no reason, and none is recorded elsewhere in this repo.

**Consequences.**
- A dashboard change is a code review and a regenerated JSON diff; CLAUDE.md says to commit the JSON with any
  change to `build.py`. Edits made in the Grafana UI are overwritten by the next `--apply`.
- A new workload needs a line in `build.py` (and, for uptime, in `uptime.yml`); apps don't register themselves.
- GitHub's cron is best-effort: it ran far less often than every 15 minutes (naip-platform#14), which leaves the
  H14 uptime outcome without enough probes.
