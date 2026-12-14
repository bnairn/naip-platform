# NP-0013: Pin propagation uses a GitHub App installation token

**Status:** Accepted. **Date:** 2026-12-14 (f8b615f, #29).

**Context.** NP-0010 authenticated downstream pin PRs with a fine-grained PAT, `NAIP_RELEASE_PAT`
(contents and pull requests write on the consumer repos). That secret was never created, so every
release since then has logged a notice and skipped the pin PRs. A PAT stored in Actions lives until
someone deletes it, and it has to be rotated by hand when it expires.

**Decision.**
- `propagate-pins.yml` mints an installation token with `actions/create-github-app-token` (pinned to a
  commit SHA) from the repository secrets `NAIP_APP_ID` and `NAIP_APP_PRIVATE_KEY`. The token's
  repository list is `releases/consumers.json`, and its permissions are contents write and pull
  requests write.
- `scripts/release.py propagate` reads that token from `NAIP_APP_TOKEN`. It does not read a PAT.
- When either app secret is unset, the workflow logs a notice and succeeds. Tagging still uses
  `GITHUB_TOKEN` on this repo and is not blocked.
- The workflows permission is not requested. A pin commit changes `pyproject.toml` and `uv.lock` only.

**Reason.** The release job should stop depending on a long-lived PAT. An installation token expires
after one hour, and the action revokes it when the job finishes (`propagate-pins.yml` times out at 30
minutes). Listing the consumer repos on the token means a later, wider app installation does not widen
what this workflow can push.

**Consequences.**
- Bryan creates the app, installs it on the consumer repos, and sets the two secrets once. The steps
  are in `docs/RELEASING.md`. There is no PAT to rotate. `NAIP_RELEASE_PAT` is unused.
- A new consumer needs a manifest row, the app installed on that repo, and its `owner/name` added to
  the workflow's `repositories` list. `tests/test_workflows.py` fails when the list and the manifest
  disagree.
- `naip-control` is not a consumer, so the app is not installed there. `naip-platform` is not in the
  token's repository list either: tags and GitHub Releases keep using `GITHUB_TOKEN`.
- If the secrets are set and the app is misconfigured, propagation fails after the tags exist. Re-run
  **Propagate pins** once the app is fixed. The tags are not moved.
