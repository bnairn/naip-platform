# naip-cost changelog

## 0.2.0 (2026-12-11)
- `Ledger.record(..., cost_usd=None)`: record a provider-reported charge instead of the price-table cost.

## 0.1.0 (2026-12-11)
- One dated price table (`PRICES_AS_OF = 2026-11-03`) for current Claude models and OpenAI embeddings, with
  cache-read, 5-minute and 1-hour cache-write rates.
- `normalize_usage()` for Anthropic (incl. the 5m/1h cache-creation split) and OpenAI usage; `compute_cost()`
  (unknown model: 0.0 and one warning).
- `Ledger` (memory / JSONL) with app, feature, user and run attribution, `spent()` and `summary(group_by=...)`.
- `BudgetGuard`: daily and/or monthly hard caps (`BudgetExceeded`) with a soft callback once per window.
- Not yet: a shared (Postgres) sink for cross-instance budgets; Langfuse holds the cross-app cost view.
