# NP-0004: 7-day `exclude-newer` cooldown

> **Amended 2026-12-15 by [NP-0019](NP-0019-apps-require-pypi-ranges.md).** The naip packages now come from
> PyPI, so the cooldown would apply to them; the template exempts each one with `exclude-newer-package`.
> The last consequence below described the URL pins.

**Status:** Accepted. **Date:** 2026-12-10 (7443dae, root `pyproject.toml`); the template got the same setting on
2026-12-11 (b10a768).

**Decision.** `[tool.uv] exclude-newer = "7 days"` in the root `pyproject.toml` and in
`template/pyproject.toml.jinja`: the resolver ignores package versions published in the last 7 days.

**Reason.** The comment beside it: "Supply-chain cooldown: don't resolve package versions published in the last
7 days." That is, a compromised release that is caught and yanked within a week never gets locked. Why 7 days
rather than another window is not recorded.

**Consequences.**
- A fix that was published less than a week ago can't be locked here until the window passes (or the setting is
  overridden for that run).
- The cooldown applies to third-party dependencies. The naip packages themselves are direct URL references
  (NP-0003) with no index upload date for `exclude-newer` to compare, so a fresh naip tag installs immediately.
