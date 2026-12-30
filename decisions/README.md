# Decision records

Significant choices in naip-platform, one file each. Records are numbered `NP-NNNN` so they can't be confused
with naip-control's decisions (`decision 0010`, `0011`, ...), which are linked by name where they apply.

Records NP-0001 to NP-0011 were written on 2026-12-14 from the code and git history, after the fact. Each one
dates the decision from the commit that introduced it and quotes the reason where a commit, PR, code comment or
doc gives one. Where none does, the record says so instead of supplying one.

Format: **Status**, **Date** (with the commit), **Context**, **Decision**, **Reason**, **Consequences**. Add a new
record for a new decision; when one is superseded, add a dated note at the top of the old record rather than
rewriting it.

| Record | Decision | Date |
|---|---|---|
| [NP-0001](NP-0001-one-uv-workspace.md) | One `uv` workspace, each package versioned on its own | 2026-12-10 |
| [NP-0002](NP-0002-naip-namespace-package.md) | All packages share the `naip` namespace package | 2026-12-10 |
| [NP-0003](NP-0003-install-from-tag-archives.md) | Apps install from tagged GitHub archives, not PyPI (superseded by NP-0019) | 2026-12-10 |
| [NP-0004](NP-0004-supply-chain-cooldown.md) | 7-day `exclude-newer` cooldown, in this repo and in the template | 2026-12-10 |
| [NP-0005](NP-0005-content-free-telemetry.md) | Telemetry carries no prompts, output or user data by default | 2026-12-10 |
| [NP-0006](NP-0006-one-price-table.md) | One dated price table, in naip-cost | 2026-12-11 |
| [NP-0007](NP-0007-events-as-otlp-logs.md) | Health and cost as OTLP log events to Grafana Cloud; traces to Langfuse | 2026-12-11 |
| [NP-0008](NP-0008-dashboards-as-code.md) | Grafana dashboards as code; uptime checks as events from GitHub Actions | 2026-12-11 |
| [NP-0009](NP-0009-release-on-version-bump.md) | Merging a version bump releases; agents never bump | 2026-12-12 |
| [NP-0010](NP-0010-downstream-pin-prs.md) | Downstream pin PRs from an allowlist; template pins stay manual | 2026-12-12 |
| [NP-0011](NP-0011-ci-pins-and-locked-installs.md) | Actions pinned to SHAs; CI installs with `--locked` | 2026-12-10, 2026-12-13 |
| [NP-0012](NP-0012-verify-release-metadata.md) | Release metadata is verified in CI before anything is tagged | 2026-12-14 |
| [NP-0013](NP-0013-github-app-installation-token.md) | Pin propagation authenticates with a GitHub App installation token | 2026-12-14 |
| [NP-0014](NP-0014-pin-every-naip-dependency.md) | Apps pin every naip package they install; propagation adds missing pins (superseded by NP-0019) | 2026-12-14 |
| [NP-0015](NP-0015-uptime-probe-on-agents-vm.md) | Uptime probes run from the naip-agents VM; GitHub's cron is the backstop | 2026-12-14 |
| [NP-0016](NP-0016-naip-neo4j-client.md) | One Neo4j client: managed transactions, narrow retries, step spans with masked queries | 2026-12-15 |
| [NP-0017](NP-0017-publish-to-pypi.md) | Publish the naip packages to PyPI with Trusted Publishing | 2026-12-15 |
| [NP-0018](NP-0018-no-neo4j-trace-sink-no-postgres-ledger.md) | No Neo4j trace sink and no Postgres ledger until a real need appears; budgets are per process | 2026-12-15 |
| [NP-0019](NP-0019-apps-require-pypi-ranges.md) | Apps require the naip packages as PyPI ranges; propagation refuses URL pins | 2026-12-15 |
| [NP-0020](NP-0020-naip-invest-job-alerts.md) | Grafana alerts as code for missed or failed naip-invest paper jobs | 2026-12-30 |
