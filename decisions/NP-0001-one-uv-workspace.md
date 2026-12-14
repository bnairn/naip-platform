# NP-0001: One uv workspace, each package versioned on its own

**Status:** Accepted. **Date:** 2026-12-10 (7443dae, naip-obs 0.1.0; members added as each package landed:
edee2c9, 7f50359, 2fdd302, 938ccf6).

**Context.** Several apps (companion, chief-of-staff, workgraph, n886b-digital-twin, swon) need the same
observability, cost, model-calling, eval and alerting code.

**Decision.** Keep all shared libraries in one repo as a `uv` workspace (`[tool.uv.workspace] members =
["packages/*"]`) with one `uv.lock`. Each package has its own `pyproject.toml`, version, `CHANGELOG.md` and tag
(`<pkg>-v<version>`). The root project (`naip-platform 0.0.0`) is never released; it exists to install every
package for tests.

**Reason.** The README states the design ("one `uv` workspace with independently versioned packages") and points
to `AI-PLATFORM-COMPONENT-PLAN.md` and the PRDs in `platform-prds/`, which are private and not in this repo. No
commit or PR here gives the reasoning for a monorepo over separate repos, or for independent versions over one
shared version. (Since 2026-12-14, new packages are specified in this repo's issues, starting with #32 and #33,
and the README no longer points at the private PRDs.)

**Consequences.**
- An app upgrades one package without taking the others (naip-llm has five tags, 0.1.0 to 0.2.2, over the same
  days naip-cost had two).
- Cross-package changes are tested together in one CI run, but released separately, so a naip-llm release that
  needs a newer naip-obs must say so in its `>=` bound (naip-llm declares `naip-obs>=0.4.0`, `naip-cost>=0.2.0`).
- A version bump changes `uv.lock`, so with `--locked` CI (NP-0011) a release PR must include `uv lock`.
