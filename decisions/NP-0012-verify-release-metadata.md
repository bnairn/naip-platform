# NP-0012: Release metadata is verified before anything is tagged

**Status:** Accepted. **Date:** 2026-12-14 (#16, naip-control standard H13).

**Context.** A version bump without a changelog heading published "No changelog entry for ..." as the GitHub
Release and as the body of every downstream pin PR. A bad `consumers.json` row only failed at propagation time,
after the tag was already out. Nothing checked either before merge.

**Decision.**
- `scripts/verify.py` checks the release metadata and exits 1 on any problem: each `packages/naip-*` version
  has a `## <version>` heading in its `CHANGELOG.md`; the root `uv.lock` lists each workspace member at its
  `pyproject.toml` version and no member that is gone; `releases/consumers.json` loads the way `propagate`
  loads it, with no repo listed twice.
- It runs in `ci.yml` and in `release.yml`'s test job, so a failing check blocks the tag.

**Reason.** naip-control's standard H13 asks for integrity checks that fail loudly, and this repo's data is its
release metadata: a mistake there ships to every app (#16).

**Consequences.**
- Bumping a version now requires renaming `## Unreleased` (or adding the heading) in the same commit.
- The `uv.lock` check overlaps `uv sync --locked` (NP-0011) but names the package and versions in the error.
- `consumers.json` rows name a repo and a `pyproject.toml`, not packages, so the check can't tell whether a
  consumer pins a package that exists; `propagate` already skips a consumer that doesn't pin the package.
  Checking that a listed repo exists would need the network and is left out.
