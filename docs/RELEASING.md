# Releasing naip packages

Each package under `packages/naip-*` is versioned on its own. The version in
`packages/<pkg>/pyproject.toml` is the release. The git tag is `<pkg>-v<version>`
(`naip-llm-v0.2.3`). Tags are lightweight and are never moved.

## Who releases

Patch and minor releases go out without a click from Bryan. When a package has entries under
`## Unreleased` and one of them is a fix, or the oldest has waited more than 3 days, an issue titled
`release <pkg> <version>` is filed: a patch when every entry is a fix, a minor when any entry adds
something. An agent opens the bump PR (the steps below, plus `uv lock` and the pin moves CLAUDE.md lists)
and labels it `release`. It is reviewed like any other PR, and it merges once CI, including
`scripts/verify.py`, is green. The pin-bump PRs that `propagate-pins.yml` then opens in the apps merge the
same way once each app's CI passes.

Still Bryan's to merge, whatever the label:

- a major version, or a 0.x minor that removes or renames a public name (mark it breaking in the changelog);
- a package's first release, which needs a PyPI pending publisher and an environment first (below);
- any PR that changes `release.yml`, `propagate-pins.yml` or `scripts/release.py`.

Before merging a release PR, the merge step reads its diff and holds it for Bryan if it is one of these, if
the version isn't one patch or minor step from the last tag, or if the new changelog section is missing,
empty or mentions a breaking change. The label doesn't decide it: any PR that changes a package's version
is checked.

## Cut a release

1. Bump `version` in `packages/<pkg>/pyproject.toml`.
2. Add a `## <version> (YYYY-MM-DD)` section at the top of `packages/<pkg>/CHANGELOG.md`.
3. Merge that commit to `main`.

`.github/workflows/release.yml` runs on that push when a package `pyproject.toml` changed:

1. `uv sync --locked`, `ruff`, `pytest` and `scripts/verify.py`. A failing check does not get a tag.
   `--locked` fails when `uv.lock` is out of date, so run `uv lock` after the version bump and commit
   `uv.lock` with it. `scripts/verify.py` fails when a package's version has no `## <version>` heading in
   its `CHANGELOG.md` (rename `## Unreleased` when you bump), when `uv.lock` lists a package at another
   version, or when `releases/consumers.json` is malformed or lists a repo twice. CI runs it on every
   pull request too, so a bump PR shows the problem before it merges.
2. `scripts/release.py detect-releases` lists packages whose `<pkg>-v<version>` tag is not on origin yet.
3. For each untagged package it creates the lightweight tag on that commit and publishes a GitHub Release.
   The release notes are the matching changelog section. (`cut-releases` run by hand, without the
   verify step, still publishes a one-line note when the section is missing.)
4. The `publish` job builds each new version from its tag and uploads it to PyPI (NP-0017). It
   uses Trusted Publishing: each PyPI project trusts `release.yml` in its own environment, `pypi-<pkg>`, so there
   is no token. If an
   upload fails, the tag and GitHub Release are already out; fix the cause and re-run the failed job
   (`skip-existing` makes that safe).
5. When one or more tags were cut, it calls `.github/workflows/propagate-pins.yml`, after `publish` has
   finished, because an app that requires naip packages from PyPI can only lock a version once it is uploaded.
   It runs even when an upload failed, so the other packages' PRs still open; an app that requires the
   package whose upload failed fails its `uv lock` in that job. After re-running the failed publish job,
   re-run propagation for that package by hand (below).

**A new package needs a PyPI pending publisher before its first release** (Bryan, once per name): on
pypi.org, **Your account → Publishing → Add a new pending publisher → GitHub**, with the package name, owner
`bnairn`, repository `naip-platform`, workflow `release.yml` and environment `pypi-<pkg>` (for example
`pypi-naip-cost`). PyPI won't register two pending publishers with identical settings, which is one reason
each package has its own environment. Without the publisher, the package's publish job fails with an OIDC
"no matching publisher" error.

Also create that GitHub environment, limited to `main`, **before** the PR that adds the package merges:
**Settings → Environments → New environment** `pypi-<pkg>` → **Deployment branches and tags → Selected
branches and tags** → add `main`. If the release run reaches the publish job first, GitHub creates the
environment itself with no branch limit, and the upload still succeeds, so nothing flags it. That happened to
`pypi-naip-agent-kit`, `pypi-naip-embeddings` and `pypi-naip-kg-schema` (naip-platform#91). To check every
environment:

```bash
gh api repos/bnairn/naip-platform/environments --jq '.environments[] | [.name, (.deployment_branch_policy|tostring)] | @tsv'
```

Each line should show `"custom_branch_policies":true`. A `null` means any branch can deploy to it.

Running the workflow again on a commit whose versions are already tagged does nothing: no new tag, no
second GitHub Release.

`workflow_dispatch` with **dry run** runs the tests and prints the untagged list, and does not tag or
open pull requests. Dry run off (the default) tags every package that still has no tag. The path
filter applies only to `push`, so **Actions → Release → Run workflow** works on current `main` even
when that click did not change a `pyproject.toml`. Use it to publish a release whose push failed
before the tag was created (for example `naip-alerts-v0.1.0`).

Versions that already have tags (`naip-obs-v0.7.0`, `naip-cost-v0.3.2`, `naip-llm-v0.4.0`,
`naip-evals-v0.1.1`, `naip-alerts-v0.2.0`, `naip-config-v0.2.0`, `naip-neo4j-v0.1.1`, `naip-embeddings-v0.2.0`,
`naip-agent-kit-v0.4.0`, and the older tags)
are left alone. Re-running the workflow does not retag them.

## Downstream pin PRs

`releases/consumers.json` lists the apps that require naip packages, and the `pyproject.toml` to edit:

| Repo | File |
|---|---|
| `bnairn/companion` | `api/pyproject.toml` |
| `bnairn/workgraph` | `pyproject.toml` |
| `bnairn/chief-of-staff` | `pyproject.toml` |
| `bnairn/n886b-digital-twin` | `pyproject.toml` |
| `bnairn/swon` | `pyproject.toml` |
| `bnairn/naip-invest` | `pyproject.toml` |

For each consumer that pins a package from this release, the workflow clones the repo, updates the pin,
runs `uv lock` in the directory that holds that `pyproject.toml`, and opens or updates a pull request
against `main`. One package uses the branch `chore/bump-<pkg>-<version>`. Several packages cut in
the same push share one PR on `chore/bump-<pkg>-<version>+<pkg>-<version>` (names sorted). The PR
links each tag and quotes the changelog. A consumer that does not require the package, or is already on
that version's range, is skipped.

The apps require the naip packages from PyPI (NP-0017, naip-platform#50) as a quoted requirement with a
version specifier, one per line or in a one-line array: `"naip-obs>=0.6.0,<0.7"`. The bump replaces the
specifier with the range from the released version up to the next breaking one: `>=0.7.0,<0.8` for 0.7.0,
`>=1.2.0,<2` for 1.2.0. Extras (`naip-llm[openai]`), the environment marker and the rest of the line stay.
The floor rises on every release, including a patch, so the bump PR is what moves the app's `uv.lock`.

A requirement with no specifier (`"naip-config"`) is left alone and the app is skipped for that package. An
app only lists the naip packages it imports; PyPI resolves the naip packages those depend on.

Propagation fails for a consumer that still installs a naip package from a naip-platform GitHub URL (a tag
archive, `git+https`, or a `{ git = ... }` table, the pins used before #50), with a message naming the
package. Move it to a PyPI range by hand. The URL-rewriting code and NP-0014's "add a pin for each new naip
dependency" step were removed once every consumer had moved.

An app with a supply-chain cooldown (`[tool.uv] exclude-newer = "7 days"`, NP-0004, as the template sets)
has to exempt the naip packages, or its `uv lock` can't see a release for 7 days and the bump PR fails. List
each naip package the app installs, directly or not:
`exclude-newer-package = { naip-obs = false, naip-config = false, ... }`. The template does this for the
packages it installs.

To preview one pin bump without pushing:

1. Actions → **Propagate pins** → **Run workflow**.
2. Package `naip-llm`, tag `naip-llm-v0.2.2`, dry run enabled.
3. Optionally set repos to a single `owner/name` from the manifest.

The manifest is the allowlist. A repo that is not listed there is not cloned.

### Add a consumer

When another app starts requiring naip packages, add a row:

```json
{ "repo": "bnairn/another-app", "pyproject": "pyproject.toml", "base": "main" }
```

Use the path of the `pyproject.toml` that contains the requirements (`api/pyproject.toml` for an app whose
project lives in a subdirectory). Install the GitHub App below on that repository as well, and add
the `owner/name` to the `repositories` list in `.github/workflows/propagate-pins.yml`. A test fails
when that list and this manifest disagree.

Template pins in `copier.yml` stay manual: move them with every release (`tests/test_template.py` fails
while they differ from the package versions). New apps copied from the template get those versions as ranges.

## One-time GitHub App

Tagging and GitHub Releases use the workflow's `GITHUB_TOKEN` (`contents: write` on this repo). Opening
pull requests on other repositories needs a token that can write to those repos. `propagate-pins.yml`
mints a one-hour installation token with `actions/create-github-app-token` (pinned by commit SHA) and
the action revokes it when the job ends. The job times out at 30 minutes. Until both `NAIP_APP_ID` and
`NAIP_APP_PRIVATE_KEY` are set, release tagging still runs. Pin propagation logs a notice and exits
successfully. A manual **Propagate pins** run, including dry run, uses the same gate.

The workflow does not read `NAIP_RELEASE_PAT`. That secret was the previous design and was never
created; leave it unset.

1. GitHub → **Settings** → **Developer settings** → **GitHub Apps** → **New GitHub App**.
2. GitHub App name: `naip-release` (any name that is still available). Homepage URL:
   `https://github.com/bnairn/naip-platform`. Uncheck **Active** under Webhook. The app receives no events.
3. Repository permissions:
   - **Contents**: Read and write (clone the consumer and push the `chore/bump-*` branch)
   - **Pull requests**: Read and write (open and update the PR)
   - **Metadata**: Read (GitHub adds this automatically)
   - **Workflows**: No access. A pin commit changes `pyproject.toml` and `uv.lock` only. GitHub refuses a
     push that edits `.github/workflows` without this permission, and this workflow does not make that edit.
4. Where can this GitHub App be installed? **Only on this account**.
5. Create the app. On its settings page, copy the numeric **App ID**.
6. **Generate a private key** and download the `.pem`. Do not commit it, and do not paste it into a
   pull request or a chat.
7. **Install App** on the `bnairn` account. Repository access: **Only select repositories**, then
   `companion`, `workgraph`, `chief-of-staff`, `n886b-digital-twin`, `swon`, and `naip-invest`.
   `naip-platform` stays off the installation: tags and GitHub Releases use `GITHUB_TOKEN`.
   `naip-control` stays off it too: it is not in `releases/consumers.json`, so pin propagation never
   clones it. The token's repository list is that manifest, in the same order, and the action looks up
   the installation through the first name (`bnairn/companion`).
8. On `bnairn/naip-platform`: **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
   Two secrets, both required before any pin PR is opened:
   - Name: `NAIP_APP_ID`. Value: the numeric App ID from step 5.
   - Name: `NAIP_APP_PRIVATE_KEY`. Value: the `.pem` file contents, including the BEGIN and END lines.

`release.yml` passes those two secrets into `propagate-pins.yml`. The minted token is handed to
`scripts/release.py propagate` as `NAIP_APP_TOKEN` and is limited to contents write and pull requests
write on the repositories listed above. If the secrets are set and the app is misconfigured (wrong key,
missing install), propagation fails and the tags from that run stay. Fix the app and re-run
**Propagate pins**.

A re-run force-updates an existing `chore/bump-*` branch from current `main` plus the pin commit. If
that consumer's `main` changed a file under `.github/workflows` after the branch was first pushed,
GitHub can reject the force-push: the app has no Workflows permission, and the push updates those
workflow files relative to the old branch tip. The failure is that one consumer. Delete the stale
`chore/bump-*` branch and re-run. Granting Workflows write would also allow the push, and would let
the token edit workflow files, which this job does not need.

## Local commands

```bash
python3 scripts/verify.py
python3 scripts/release.py detect-releases
python3 scripts/release.py extract-changelog naip-llm
python3 scripts/release.py bump-pin --package naip-llm --tag naip-llm-v0.2.2 --file pyproject.toml --inplace
```

`detect-releases` prints JSON. In GitHub Actions it also writes `has_releases`, `count`, and `releases`
to `GITHUB_OUTPUT`. `bump-pin` moves the PyPI range of the tag's package; with `--inplace` it prints
`changed=true` or `changed=false`.
