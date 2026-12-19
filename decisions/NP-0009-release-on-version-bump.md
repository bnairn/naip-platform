# NP-0009: Merging a version bump releases; agents never bump

**Status:** Accepted. **Date:** 2026-12-12 (7374bfa, #3 "Add release tagging and downstream pin propagation",
merged 2026-12-13 03:46 UTC; fixed by aba0dd1, #5). The agent rule dates from 2026-12-13 (92a9563, #12) and
naip-control decision 0011.

**Context.** The tags that existed before #3 (naip-obs-v0.1.0 to naip-llm-v0.2.2) were not made by a workflow.
Apps installed by tag then (NP-0003), so a tag was a release. Since NP-0019 they install from PyPI, which
`release.yml` uploads from the same tag (NP-0017).

**Decision.**
- The `version` in `packages/<pkg>/pyproject.toml` is the release. `release.yml` runs on every push to `main`
  that touches a package `pyproject.toml`: it runs the tests, finds versions with no `<pkg>-v<version>` tag on
  origin (`scripts/release.py detect-releases`), creates a lightweight tag and a GitHub Release from the
  `## <version>` section of the changelog, then calls pin propagation (NP-0010).
- Existing tags are never moved; re-running on a tagged commit does nothing.
- Releasing is Bryan's step. Agent PRs never change a package `version`; they describe changes under
  `## Unreleased` in the package's `CHANGELOG.md` (CLAUDE.md).

**Amended 2026-12-19 (naip-control decision 0018).** Patch and minor releases no longer wait for Bryan. A
`release <pkg> <version>` issue is filed for each package with due `## Unreleased` entries, and its bump PR,
labelled `release`, merges once it's reviewed and CI is green. A major version, a package's first release, a
breaking change and changes to `release.yml`, `propagate-pins.yml` or `scripts/release.py` stay his. The rest
of this record stands: the version field is still the release. See "Who releases" in `docs/RELEASING.md`.

**Reason.** #3's body states the behaviour ("Merging a version bump ... now tags that package and opens pin-bump
PRs on the apps that depend on it") but not why releases are driven by the version field rather than by pushing
a tag. The agent rule's reason is in naip-control decision 0011: "tagging a release stays with Bryan (a tag is
what every app installs)", and in CLAUDE.md: "Merging that releases it."

**Consequences.**
- A reviewer must treat any `version` change in a PR as a release of that package to every downstream app.
- `## Unreleased` must be renamed to `## <version>` when the version is bumped, or the release notes fall back to
  "No changelog entry".
- A dependency-only change to a package `pyproject.toml` also runs the workflow (tests, then no new tag).
