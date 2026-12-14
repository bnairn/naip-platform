# NP-0006: One dated price table, in naip-cost

**Status:** Accepted. **Date:** 2026-12-11 (edee2c9: naip-cost 0.1.0; naip-obs 0.2.0 drops its own table).

**Context.** naip-obs 0.1.0 (2026-12-10) had its own price table in `naip/obs/pricing.py`. naip-cost added a
ledger and budgets that also need prices.

**Decision.** `packages/naip-cost/src/naip/cost/pricing.py` is the only price table: USD per million tokens,
dated by `PRICES_AS_OF`, with the source cited in the module docstring. naip-obs, naip-llm and naip-evals all
price through `naip.cost.compute_cost()`. naip-obs keeps no table: without naip-cost installed, spans record
tokens and no cost. A provider-reported charge (OpenRouter's `usage.cost`) wins over the table
(naip-obs 0.4.0 / naip-cost 0.2.0, 7f50359).

**Reason.** In `naip/obs/pricing.py`: "naip-obs never keeps its own table, so two tables can't disagree." The
table's docstring: "update here, bump the version, every app follows."

**Consequences.**
- A wrong price is wrong everywhere at once: spans, `llm` events (`cost_usd`), the dashboards, ledgers, budget
  guards and naip-control's H16 cost outcome. naip-platform#7 (Haiku 5.5 long-context rate) was this case.
- A price change reaches an app only after a naip-cost release and a pin bump.
- CLAUDE.md requires a cited source with every price change.
