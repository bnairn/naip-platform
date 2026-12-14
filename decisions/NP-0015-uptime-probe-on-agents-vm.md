# NP-0015: Uptime probes run from the naip-agents VM; GitHub's cron is the backstop

**Status:** Accepted (2026-12-14). Bryan approved naip-platform#14, whose recommended option this is. It takes
effect when he installs the units and the token on the VM (`deploy/vm/README.md`). Amends NP-0008.

**Context.** NP-0008 put the uptime checks in a GitHub Actions workflow on a `*/15` cron. GitHub ran it 4 times
between 2026-12-12 00:09 and 2026-12-13 21:18 UTC (1 dispatch, 3 schedules), against about 180 expected. H14
judges uptime only from 24 or more probes a week per workload, so it never judged ari, chief-of-staff or
workgraph, and an outage could go unseen for 12 hours or more. companion#130 reached the same conclusion for
Ari's own check: GitHub's cron is a backstop, not a monitor.

**Decision.**
- `scripts/uptime.py` runs the same three checks and sends the same `uptime` events, from a systemd timer on
  the always-on naip-agents VM every 5 minutes (`deploy/vm/naip-uptime.{service,timer}`). Standard library
  only, so the VM needs no venv; the token is resolved by `op run` like the loop's other units.
- `uptime.yml` keeps running as a backstop (it still probes if the VM is down).
- Each event carries `source` (`vm` or `github`), so the two can be told apart.
- The check list lives in both places; `tests/test_uptime.py` fails when they differ.

**Alternatives.** An external monitor (UptimeRobot, Better Stack, Healthchecks.io) adds a service and an
account. Lowering H14's probe threshold would let 4 probes judge a 99.5% target.

**Consequences.**
- About 2,000 probes a week per workload instead of a handful, so H14 can judge uptime and a down service shows
  within 5 minutes on the dashboard.
- The VM checks from one place (the VM's region and network); a VM outage stops the probes, and then only the
  GitHub backstop reports.
- The VM holds the Grafana events token (through 1Password); installing it is Bryan's step.
- A new workload needs a check in `scripts/uptime.py` and in `uptime.yml`, and the script reinstalled on the VM.
