# NP-0010: Downstream pin PRs from an allowlist; template pins stay manual

**Update (2026-12-14):** The fine-grained PAT described below is superseded by a GitHub App installation
token. See [NP-0013](NP-0013-github-app-installation-token.md). The allowlist, the skip when that
credential is unset, and manual template pins are unchanged.

**Status:** Accepted. **Date:** 2026-12-12 (7374bfa, #3). n886b-digital-twin and swon were added to the manifest
in aba0dd1 (#5, the same day); #3's body lists three consumers.

**Decision.**
- `releases/consumers.json` lists each downstream repo, the `pyproject.toml` holding its pins and the PR base
  branch. It is the allowlist: an unlisted repo is never cloned.
- After a release, `propagate-pins.yml` runs `scripts/release.py propagate`: for each consumer that pins a
  released package and isn't already on the tag, it rewrites the pin (archive, `git+https`, zip, extras or a
  `{ git, tag }` table; the rest of the line is kept), runs `uv lock` beside that `pyproject.toml`, and opens or
  updates a PR on `chore/bump-<pkg>-<version>` (several packages from one push share one PR).
- It authenticates with a separate fine-grained PAT, `NAIP_RELEASE_PAT` (contents and pull requests write on the
  consumer repos only). Without the secret it logs a notice and succeeds, so tagging is never blocked.
- The template's version defaults in `copier.yml` are not updated by the workflow.

**Reason.** From #3 and `docs/RELEASING.md`: the workflow's own `GITHUB_TOKEN` can't open PRs in other repos, so
a separate token is needed, and a missing token must not fail a release that already tagged. Why the template
pins stay manual is not recorded ("Template pins in `copier.yml` stay manual" is stated without a reason).

**Consequences.**
- Each app's own CI is the downstream test of a release (naip-control decision 0012 describes this rollout).
- A new app must be added to the manifest and to the PAT's repository list before it gets pin PRs.
- After a release the `copier.yml` defaults, README tables and install blocks, and the tags quoted in
  `docs/RELEASING.md` must be bumped by hand (CLAUDE.md lists them); a missed `copier.yml` pin gives new apps the
  old version.
