# NP-0011: Actions pinned to commit SHAs; CI installs with `--locked`

**Status:** Accepted. **Date:** 2026-12-10 (ff9cc95, "ci: pin actions to commit SHAs") and 2026-12-13 (2fd70f0,
#11, closing #8).

**Decision.**
- Every third-party GitHub Action in this repo and in the template is referenced by full commit SHA, with the
  version as a comment (`actions/checkout@11d5960... # v4`).
- `ci.yml` and the test job in `release.yml` run `uv sync --locked`, `uv run --locked ruff check .` and
  `uv run --locked pytest -q`, so CI fails on a stale `uv.lock` instead of silently re-resolving.

**Reason.**
- SHA pins: the commit gives no reason. (A tag such as `v4` can be moved by the action's owner; a SHA can't. That
  is the usual reason, but this repo doesn't record it as Bryan's.)
- `--locked`: naip-control decision 0010 (H3: "CI and Docker builds install from [the lockfile] in a mode that
  fails on a stale lock"), applied here by #11 after the audit filed #8.

**Consequences.**
- Updating an action means looking up the new SHA.
- Any dependency or version change must be followed by `uv lock` and a committed `uv.lock`, or CI and the
  release workflow fail.
- The template applies the same rule to generated apps (naip-platform#20): copier runs `uv lock` after
  generating, and the generated CI, deploy and Dockerfile install with `uv sync --locked`.
