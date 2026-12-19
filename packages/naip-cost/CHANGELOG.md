# naip-cost changelog

## Unreleased
- `naip.cost.__version__` is `"0.3.1"`, matching the package version. The 0.3.1 release still reported
  `"0.3.0"` (#115).

## 0.3.1 (2026-12-16)
- Price for `grok-4.20` (`x-ai/grok-4.20` through OpenRouter): $1.25 input, $2.50 output, $0.20 cached input
  per MTok, from OpenRouter's public models API read 2026-12-16; no cache-write price is listed. Companion's
  production model was recorded at $0 whenever OpenRouter didn't report a charge.
- `gpt-4o` and `gpt-4o-mini` prices confirmed on 2026-12-16 against the same API (it passes through OpenAI's
  list prices); unchanged.
- Voyage embedding prices (input only, per MTok), from Voyage's pricing page read 2026-12-16: `voyage-4-large`
  $0.12, `voyage-4` $0.06, `voyage-4-lite` $0.02, and the older `voyage-3-large` $0.18, `voyage-3.5` $0.06,
  `voyage-3.5-lite` $0.02. Without them a Voyage embedding call was recorded at $0. The voyage-4 free-token
  allowance is ignored; every model is priced at list.
- `text-embedding-3-small` ($0.02) and `text-embedding-3-large` ($0.13) re-checked on 2026-12-16 against
  OpenRouter's models API (OpenAI's list price): unchanged. `PRICES_AS_OF` is now `2026-12-16`; the module
  docstring dates each source (Anthropic figures are still from 2026-11-03).
- Prices for `gpt-4o` ($2.50/$10.00, cached input $1.25 per MTok) and `gpt-4o-mini` ($0.15/$0.60, cached
  $0.075), OpenAI's list prices. Without them these calls were recorded at $0 unless the provider reported a
  charge.
- `price_for()` resolves `anthropic/`, `openai/` and `x-ai/` prefixed ids (OpenRouter's form) to the bare id
  for every model, not only the three listed in `ALIASES`.
- Fix: `Ledger.entries()`, `spent()` and `summary()` raised `TypeError` for a timezone-naive `since`
  (a `datetime` or an ISO string with a time and no offset), and so did `BudgetGuard.check(now=...)` with a
  naive `now`. A naive bound is now read as UTC, like the entries' timestamps.
- README: `compute_cost()`'s token keywords are `input_tokens`/`output_tokens` (and the cache fields), with
  no `in_tokens`/`out_tokens` aliases.

## 0.3.0 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links.
- Fix: Claude Haiku 5.5 prompts over 100K tokens were priced at the short-prompt rate ($0.10/$0.50 per
  MTok) instead of $0.50/$2.50, so `compute_cost()`, ledger entries, traces and `cost_usd` guards reported a
  fifth of the real cost. `ModelPrice` takes an optional `LongContextTier` (threshold and prices);
  `compute_cost()` uses it when the prompt (input + cache read + cache writes) is over the threshold.
- Fix: Claude Fable 5.1 cache reads were priced at the 0.1x default ($1.00 per MTok) instead of $0.25
  (0.025x, per the claude-api skill's prompt-caching "Economics" section), overstating their cost 4x.
  Fable 5 keeps 0.1x.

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
