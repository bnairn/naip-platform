# NP-0014: Apps pin every naip package they install; propagation adds missing pins

**Status:** Proposed (2026-12-14). Asked for by Bryan the same day. This changes the release path, so it takes
effect when he merges the PR.

**Context.** The apps install naip packages from tag archives (NP-0003), and none of them are on PyPI (checked
2026-12-14: `pypi.org/simple/naip-*` is 404 for all seven names). An app lists every naip package it uses as a
direct URL dependency. That's the only reason `naip-llm`'s requirement on `naip-obs` resolves: uv uses the app's
own `naip-obs @ <url>` entry for it. When a release makes a package depend on a naip package an app doesn't
list (naip-obs on naip-config, from naip-platform#32), `uv lock` looks that name up on PyPI. Today that fails.
If someone registered the name there, the app would install their code.

**Decision.**
- `scripts/release.py propagate` pins, in each consumer it bumps, every naip package the bumped packages need
  (directly or through each other) that the consumer doesn't pin yet. The new line copies the format of an
  existing pin, at the dependency's current tag, and goes into the same PR (`add_missing_pins`).
- It refuses rather than guesses: a dependency with no tag yet, a pin that isn't one quoted item per line, or a
  URL with no `subdirectory` fragment fails that consumer with a message saying what to add by hand.
- `scripts/verify.py` fails when a package requires a `naip-*` name that isn't a package in this workspace, so
  a typo can't send a lookup to PyPI either.
- A new naip package is released before any package that depends on it (its tag must exist when the dependent
  propagates).

**Consequences.**
- A release that adds a naip dependency needs no manual step in the apps. Tried against all five consumers'
  current `pyproject.toml` with a simulated naip-obs that requires naip-config: each gets one new pin in its
  existing format.
- The PyPI names stay unclaimed. Registering placeholders for the `naip-*` names on PyPI would close the
  remaining gap (an app that hand-edits a pin away); that is Bryan's call, since it publishes under his
  account.
