# NP-0017: Publish the naip packages to PyPI with Trusted Publishing

- Status: Accepted (2026-12-15, Bryan merged naip-platform#49; all seven packages published the same day)
- Date: 2026-12-15

## Context

Apps install each naip package from a GitHub tag archive URL (`naip-obs @ https://github.com/.../naip-obs-v0.5.0.tar.gz#subdirectory=...`).
None of the names is registered on PyPI. If an app ever lists a naip package without its URL, by a hand edit or
a missed pin, the installer looks for it on PyPI, where anyone could publish that name (dependency confusion).
NP-0014 and `verify.py` stop that inside this repo's tooling, but not a hand edit in an app.

The URL pins also make the platform harder to use than a normal dependency: every transitive naip dependency
must be listed in each app (NP-0014), versions can't be ranges, and Dependabot can't bump them.

naip-platform is public, so publishing the packages exposes nothing that isn't already readable.

## Decision

Publish every naip package to PyPI from `release.yml`, using PyPI **Trusted Publishing**:

- After `release.yml` tags a version and publishes its GitHub Release, a `publish` job builds that package's
  sdist and wheel from the **tag** (never from `main`) and uploads them with `pypa/gh-action-pypi-publish`.
- Each PyPI project trusts the workflow `bnairn/naip-platform` / `release.yml` in its own environment,
  `pypi-<package>`, through GitHub's OIDC token. No PyPI API token exists anywhere to leak or rotate, and one
  package's publish job can't upload another package. (PyPI also refuses two pending publishers with identical
  settings, so a shared environment wouldn't register for more than one new name.)
- Each `pypi-<package>` environment only allows deployments from `main`. Create it with that limit before the
  package's first release run: a run that gets there first creates the environment with no branch limit
  (naip-platform#91).
- Merging a version bump stays the release (NP-0009); it now also publishes to PyPI. `skip-existing` makes a
  re-run safe.
- Packages carry `readme`, `license = "MIT"` and source/changelog URLs, so the PyPI pages say what they are.

The first PyPI version of each package is its next release, so every published version carries that metadata.
Older tags stay on GitHub only.

## Consequences

- The seven names belong to this project on PyPI, which closes the dependency-confusion gap for good.
- Bryan does a one-time setup: a PyPI account with 2FA, and a pending trusted publisher for each package name.
  A new package needs its own pending publisher and `pypi-<package>` environment before its first release, or its publish job fails (the tag
  and GitHub Release still go out; re-run the job after adding the publisher).
- Apps can move from URL pins to normal version requirements (`naip-obs>=0.6,<0.7`, with `uv.lock` pinning the
  exact version). That migration, and simplifying `propagate-pins.yml` once no app uses URL pins, is a
  follow-up issue, done app by app. Until then URL pins keep working unchanged. (Done 2026-12-15 in
  naip-platform#50: all five apps and the template use ranges, and propagation dropped URL pins; NP-0019.)
- Rejected: a private index (Google Artifact Registry) would need credentials on every machine that installs,
  including Cloud Build, the VPS and local machines, for no benefit, since the code is already public.
  Rejected: placeholder 0.0.0 packages only reserve the names; publishing does that and also removes the URL
  pins.
