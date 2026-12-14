# NP-0002: All packages share the `naip` namespace package

**Status:** Accepted. **Date:** 2026-12-10 (7443dae, `naip.obs`).

**Context.** Five separately installed distributions (`naip-obs`, `naip-cost`, ...) need import names.

**Decision.** Every package installs under `naip.<name>` (`naip.obs`, `naip.cost`, `naip.llm`, `naip.evals`,
`naip.alerts`). No package ships `src/naip/__init__.py`, so `naip` is an implicit (PEP 420) namespace package
that the installed wheels share. Each wheel's hatch target is `packages = ["src/naip"]`. ruff treats `naip` as
first-party.

**Reason.** Not recorded in any commit, PR or doc in this repo.

**Consequences.**
- Apps write `from naip import obs` / `from naip.llm import LLM` whatever subset they install.
- Adding `src/naip/__init__.py` to any package would break the others' imports in an app that installs both;
  don't.
- Optional cross-package features work by import probing: naip-obs prices spans only if `naip.cost` imports
  (`naip/obs/pricing.py`), and naip-evals imports `naip.cost` and `naip.llm` lazily.
