# naip-platform: notes for Claude

Shared libraries for Bryan's apps (one `uv` workspace, each package versioned on its own), the copier
template for new apps, and the Grafana dashboards. Apps install the packages from PyPI (NP-0019),
so what lands on `main` here reaches companion, workgraph, chief-of-staff, n886b-digital-twin, swon and
naip-invest.

## Commands

Run from the repo root. CI (`.github/workflows/ci.yml`) runs exactly these on every push and PR:

```bash
uv sync --locked                 # fails if uv.lock is stale; run `uv lock` after changing dependencies
uv run --locked ruff check .     # lint (ruff config in the root pyproject.toml, line length 120)
uv run --locked coverage run -m pytest -q   # all package tests plus tests/ (no network, no API keys)
uv run --locked coverage report --fail-under=70   # packages/*/src and scripts/; gate 70% (H17)
uv run --locked python scripts/verify.py   # release metadata: changelog heading per version, uv.lock, consumers.json
```

- `ruff format` is not enforced: on 2026-12-13 it would rewrite 43 of 54 files, the READMEs included.
  Don't run it over the tree. Match the surrounding style in lines you change.
- `python3 dashboards/build.py` regenerates `dashboards/*.json` and `dashboards/alerts.json`; commit
  them with any change to `build.py` or `alerts.py`. `--apply` uploads dashboards and provisions the
  naip-invest paper and live job alerts. After a merge to `main`, `.github/workflows/grafana-apply.yml`
  runs that apply; don't run `--apply` yourself. Import, apply, and Bryan's one-time grant:
  `dashboards/README.md`. Live rules follow `LIVE_ALERTS_PAUSED` and stay paused until the live
  schedulers start.
- `python3 scripts/release.py detect-releases` lists package versions that have no tag on origin yet.
  It is read-only. Don't run `cut-releases`.

## Layout

- `packages/naip-{obs,cost,llm,evals,alerts,config,neo4j,kg-schema,agent-kit,embeddings,slack}/`: one library each,
  with its own `pyproject.toml`, `CHANGELOG.md`, `src/naip/<name>/` (`naip/kg_schema/` for naip-kg-schema,
  `naip/agent_kit/` for naip-agent-kit) and `tests/`. They share the `naip` namespace package.
- `template/` + `copier.yml`: the app template (`uvx copier copy --trust gh:bnairn/naip-platform my-app`).
  `template/CLAUDE.md.jinja` is the CLAUDE.md of the generated apps, not of this repo.
- `scripts/release.py`, `releases/consumers.json`, `.github/workflows/release.yml` and
  `propagate-pins.yml`: tagging and downstream pin PRs (see `docs/RELEASING.md`). `tests/` covers these.
- `dashboards/build.py`: Grafana dashboards as code. `dashboards/alerts.py`: Grafana alert rules for
  missed or failed naip-invest paper and live jobs, applied by the same `--apply` and by
  `.github/workflows/grafana-apply.yml` after a merge to `main`. Live rules stay
  paused behind `LIVE_ALERTS_PAUSED`. `scripts/uptime.py` + `deploy/vm/`: endpoint checks
  from a timer on the naip-agents VM (installing it is Bryan's step); `.github/workflows/uptime.yml`: the same
  checks as a backstop. Change a check in both (`tests/test_uptime.py` compares them).
- `docs/RELEASING.md`: the release process.
- `ARCHITECTURE.md`: how the pieces fit, including the event schema the dashboards and naip-control's
  `tools/outcomes.py` depend on. Update it when you change an event, a package's public API or a workflow.
- `decisions/`: decision records `NP-NNNN` (the prefix keeps them apart from naip-control's numbered
  decisions). Add one for a significant choice.

## Guardrails

- **Merging a `dashboards/` change applies it to production Grafana** (`grafana-apply.yml`). A PR that
  changes `LIVE_ALERTS_PAUSED`, the notification policy, the contact point or the rule set (adds, removes
  or changes alert conditions) is `needs-approval`. Bryan merges it. Dashboard panel changes merge normally.
- **Change a package's `version` only in a release PR. Merging it releases the package.**
  `release.yml` runs on every push to `main` that touches `packages/naip-*/pyproject.toml`. It tags each
  package version that has no `<pkg>-v<version>` tag yet, publishes a GitHub Release from the changelog,
  and `propagate-pins.yml` opens pin-bump PRs in every downstream app. Other PRs leave `version` alone
  and describe the change under a `## Unreleased` heading at the top of the package's `CHANGELOG.md`.
  Changing a package's dependencies in its `pyproject.toml` also starts the workflow, but it tags
  nothing new while the version is unchanged. Say in the PR that it was triggered.
- **Release PRs** answer a `release <pkg> <version>` issue (see "Who releases" in `docs/RELEASING.md`): bump
  the version, rename `## Unreleased` to `## <version> (<YYYY-MM-DD>)`, run `uv lock`, move the pins below,
  and label the PR `release`. A patch or minor release with green CI merges without Bryan. A major version,
  a package's first release, a breaking change and any change to `release.yml`, `propagate-pins.yml` or
  `scripts/release.py` stay his to merge. Don't put any of those in a release PR.
- **When a version is released, every pin moves with it**: the package table at the top of README.md,
  both install blocks in README.md, the template default in `copier.yml` (`naip_obs`, `naip_cost`, ...), and
  the tag names quoted in `docs/RELEASING.md`. The workflow updates the downstream apps but not the
  template, so a missed `copier.yml` pin gives new apps the old version. Grep for the old version.
- **Template changes reach every app generated afterwards**, and existing apps when they run
  `uvx copier update`. Say so in the PR and list what a generated app gets differently.
  `tests/test_template.py` renders the app for each combination of the optional packages and runs its ruff
  and tests against this workspace, offline; it doesn't run copier itself or `uv lock` against PyPI. If you
  change the template, also render it with copier into a scratch directory and say whether you did.
- Packages must not log or trace prompts, model output or user data by default (`NAIP_CAPTURE_PAYLOADS`
  and naip-alerts' `content_free` exist for this). Tests use fakes; no live model calls or API spend.
- `.github/workflows/secrets.yml` runs gitleaks on every push and PR, over every commit in the PR, so a
  fix-up commit can't clear a finding. Fake credentials in tests must be short and low-entropy (`"fake-key"`).
  If it reports a real secret, don't allowlist it or disable the job: report the file, commit and rule (never
  the value) and leave rotation to Bryan. A false positive goes in `.gitleaksignore` with its fingerprint
  and a one-line reason.
- Prices live in one place, `packages/naip-cost/src/naip/cost/pricing.py` (dated `PRICES_AS_OF`). Cite
  the source when you change one.
