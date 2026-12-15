# NP-0019: Apps require the naip packages as PyPI ranges; propagation refuses URL pins

**Status:** Accepted. **Date:** 2026-12-15 (naip-platform#50, step 3). Supersedes NP-0003 and NP-0014; amends
NP-0004 for the naip packages.

**Context.** NP-0017 put every naip package on PyPI. naip-platform#50 then moved the five apps in
`releases/consumers.json` from tag-archive URLs to ranges, one PR per app (swon#38, workgraph#67,
chief-of-staff#62, n886b-digital-twin#60, companion#164), after #56 taught propagation to bump ranges.
On 2026-12-15 none of the five `pyproject.toml` files on `main` has a naip-platform URL. The template still
generated URL pins, and `scripts/release.py` still carried the URL rewriting and NP-0014's `add_missing_pins`.

**Decision.**
- An app requires each naip package it imports from PyPI, from a released version up to the next breaking one:
  `"naip-obs>=0.6.0,<0.7"` (0.x breaks on the minor, 1.0 and later on the major). `uv.lock` pins the exact version.
  It doesn't list naip packages it only gets through another naip package.
- `scripts/release.py` bumps only those ranges. The URL, `git+https` and `{ git = ... }` rewriting and
  `add_missing_pins` are gone. A consumer that still has a naip-platform URL pin fails propagation with a message
  naming the package, instead of being skipped silently.
- The template generates the same ranges from the versions in `copier.yml`, drops `allow-direct-references`,
  and exempts each naip package it installs from the 7-day cooldown with
  `exclude-newer-package = { naip-obs = false, ... }`.

**Reason.** The issue (#50) asks for it once no consumer uses URL pins. Keeping the URL code meant maintaining
and testing paths nothing exercised, and a consumer that went back to a URL pin would have been bumped by the old
code with nobody noticing it was off PyPI. Without the cooldown exemption a generated app can't lock a naip
release for 7 days (checked with a scratch app in #56), so its bump PR would fail. The naip packages are
built from this repo's tags by its own Trusted Publishing workflow (NP-0017), so the cooldown protects against
nothing there that review of this repo doesn't.

**Consequences.**
- Every bump PR also moves the floor, including for a patch, so the PR is what changes the app's lock.
- A new app copied from the template starts on the versions in `copier.yml`. `tests/test_template.py` fails
  while those differ from the package versions, so a release PR has to move them (CLAUDE.md already required it).
- The five current apps don't set `exclude-newer`; one that adds it must add the exemptions too
  (`docs/RELEASING.md`).
- `scripts/verify.py` keeps its check that every `naip-*` requirement names a workspace package: a misspelt name
  would now resolve to whatever PyPI has under it.
