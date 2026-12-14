# Releasing naip packages

Each package under `packages/naip-*` is versioned on its own. The version in
`packages/<pkg>/pyproject.toml` is the release. The git tag is `<pkg>-v<version>`
(`naip-llm-v0.2.2`). Tags are lightweight and are never moved.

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
4. When one or more tags were cut, it calls `.github/workflows/propagate-pins.yml`.

Running the workflow again on a commit whose versions are already tagged does nothing: no new tag, no
second GitHub Release.

`workflow_dispatch` with **dry run** runs the tests and prints the untagged list, and does not tag or
open pull requests. Dry run off (the default) tags every package that still has no tag. The path
filter applies only to `push`, so **Actions → Release → Run workflow** works on current `main` even
when that click did not change a `pyproject.toml`. Use it to publish a release whose push failed
before the tag was created (for example `naip-alerts-v0.1.0`).

Current versions that already have tags (`naip-obs-v0.5.0`, `naip-cost-v0.2.0`, `naip-llm-v0.2.2`,
`naip-evals-v0.1.0`, and the older tags) are left alone. Merging this workflow does not retag them.

## Downstream pin PRs

`releases/consumers.json` lists the apps that pin this repo, and the `pyproject.toml` to edit:

| Repo | File |
|---|---|
| `bnairn/companion` | `api/pyproject.toml` |
| `bnairn/workgraph` | `pyproject.toml` |
| `bnairn/chief-of-staff` | `pyproject.toml` |
| `bnairn/n886b-digital-twin` | `pyproject.toml` |
| `bnairn/swon` | `pyproject.toml` |

For each consumer that pins a package from this release, the workflow clones the repo, updates the pin,
runs `uv lock` in the directory that holds that `pyproject.toml`, and opens or updates a pull request
against `main`. One package uses the branch `chore/bump-<pkg>-<version>`. Several packages cut in
the same push share one PR on `chore/bump-<pkg>-<version>+<pkg>-<version>` (names sorted). The PR
links each tag and quotes the changelog. A consumer that does not pin the package, or is already on
that tag, is skipped.

Pins that are updated:

- `https://github.com/bnairn/naip-platform/archive/refs/tags/<tag>.tar.gz#subdirectory=packages/<pkg>` (what the apps use today)
- `git+https://github.com/bnairn/naip-platform.git@<tag>#subdirectory=packages/<pkg>`
- the same URLs as `.zip`, without `#subdirectory`, with extras (`naip-llm[openai]`), or as a
  `{ git = "...", tag = "..." }` / `rev` table

The subdirectory fragment and the rest of the line are left as they are. Only the tag changes.

To preview one pin bump without pushing:

1. Actions → **Propagate pins** → **Run workflow**.
2. Package `naip-llm`, tag `naip-llm-v0.2.2`, dry run enabled.
3. Optionally set repos to a single `owner/name` from the manifest.

The manifest is the allowlist. A repo that is not listed there is not cloned.

### Add a consumer

When another app starts pinning naip tags, add a row:

```json
{ "repo": "bnairn/another-app", "pyproject": "pyproject.toml", "base": "main" }
```

Use the path of the `pyproject.toml` that contains the pin (`api/pyproject.toml` for an app whose
project lives in a subdirectory). Grant the PAT below access to that repository as well.

Template pins in `copier.yml` stay manual. New apps copied from the template pick up the defaults there.

## One-time `NAIP_RELEASE_PAT`

Tagging and GitHub Releases use the workflow's `GITHUB_TOKEN` (`contents: write` on this repo). Opening
pull requests on other repositories needs a separate token. Until `NAIP_RELEASE_PAT` exists, release
tagging still runs. Pin propagation logs a notice and exits successfully.

1. GitHub → **Settings** → **Developer settings** → **Personal access tokens** → **Fine-grained tokens** → **Generate new token**.
2. Resource owner: `bnairn`.
3. Repository access: **Only select repositories**, then `companion`, `workgraph`, `chief-of-staff`, `n886b-digital-twin`, and `swon`.
4. Permissions:
   - **Contents**: Read and write (push the `chore/bump-*` branch)
   - **Pull requests**: Read and write (open and update the PR)
   - **Metadata**: Read (added automatically)
5. Generate the token and copy it. Fine-grained tokens expire; create a new one and update the secret before that date.
6. On `bnairn/naip-platform`: **Settings** → **Secrets and variables** → **Actions** → **New repository secret**.
   - Name: `NAIP_RELEASE_PAT`
   - Value: the token

`release.yml` passes that secret into `propagate-pins.yml`. No other secret name is read.

## Local commands

```bash
python3 scripts/verify.py
python3 scripts/release.py detect-releases
python3 scripts/release.py extract-changelog naip-llm
python3 scripts/release.py bump-pin --package naip-llm --tag naip-llm-v0.2.2 --file pyproject.toml --inplace
```

`detect-releases` prints JSON. In GitHub Actions it also writes `has_releases`, `count`, and `releases`
to `GITHUB_OUTPUT`. `bump-pin --inplace` prints `changed=true` or `changed=false`.
