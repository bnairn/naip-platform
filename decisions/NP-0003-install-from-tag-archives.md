# NP-0003: Apps install from tagged GitHub archives, not PyPI

> **Superseded 2026-12-15 by [NP-0019](NP-0019-apps-require-pypi-ranges.md).** The packages are on PyPI
> (NP-0017), every app requires them as version ranges, the template generates ranges, and
> `scripts/release.py` no longer rewrites URL pins (naip-platform#50).

**Status:** Accepted. **Date:** 2026-12-10 (7443dae, README "Install in an app").

**Context.** The apps need a pinned, reproducible way to install a package from this repo.

**Decision.** Apps pin each package to the tag's source archive with a subdirectory fragment:

```
naip-obs @ https://github.com/bnairn/naip-platform/archive/refs/tags/naip-obs-v0.5.0.tar.gz#subdirectory=packages/naip-obs
```

Nothing is published to PyPI. The template does the same (`template/pyproject.toml.jinja`, with
`allow-direct-references = true`).

**Reason.** The README gives one: "Pin tags (no git needed in the image)", that is, an archive URL installs in a
Docker build without git, unlike a `git+https` URL. Why not PyPI (or a private index) is not recorded.

**Consequences.**
- A tag is the release; tags are never moved (`docs/RELEASING.md`). Changing what an app runs means a new tag
  and a pin bump in the app.
- The repo has to stay readable by the apps' build environments (naip-control decision 0011 notes it is public).
- `scripts/release.py bump-pin` rewrites both the archive form and `git+https` pins (NP-0010).
