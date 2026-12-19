# Changelog

## 0.4.0 (2026-12-19)
- Structured output (`call(..., output=Model)`) checks the stop reason before it validates. The Anthropic
  backend used the SDK's `messages.parse()`, which validated the JSON inside the call, so a `max_tokens`
  cut-off became two paid calls and `InvalidOutput`, and a refusal whose text wasn't JSON became `InvalidOutput`
  instead of moving to the next fallback model. Neither call's usage reached the span or the ledger. Now a
  cut-off raises `TruncatedResponse` after one call, a refusal raises `Refused` and falls back, and every
  call's usage and spend are recorded, including an answer that fails validation.
- The Anthropic backend sends the schema with `messages.create` in `output_config.format` (from
  `anthropic.transform_schema`), not `messages.parse(output_format=...)`. The schema sent is the one `parse()` built.
- Backends now return `Raw.parsed=None` for structured output; `LLM` validates `Raw.text` with
  `output.model_validate_json` after recording usage. A custom backend that fills `parsed` itself still wins.
  A clean stop with invalid JSON is retried once on the same model, then `InvalidOutput`, as before.

## 0.3.0 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links.
- `LLM.from_env()` and the OpenRouter backend read every variable through naip-config (`env_str`, `env_int`,
  `env_float`, `env_list` and the `names` constants). New dependency: `naip-config>=0.1.0`. Same variable
  names and defaults.
- A non-numeric `NAIP_LLM_TIMEOUT` or `NAIP_LLM_MAX_RETRIES` still raises `ValueError`; it is now naip-config's
  `ConfigError` (a `ValueError`), whose message names the variable.
- Values are stripped, and a blank or whitespace-only value counts as unset (e.g. `NAIP_LLM_BACKEND=" "` is
  the anthropic default, and a blank `OPENROUTER_BASE_URL` falls back to OpenRouter's URL rather than `""`).

## 0.2.3 (2026-12-13)
- `Result.cost_usd` is now always filled for models in naip-cost's price table: the provider's charge
  when it reports one (OpenRouter), else priced from the token counts. Anthropic reports no charge, so it
  was `None`, and code that read it (the Chief of Staff eval's spending guard) saw $0.00. Models not in the
  table (e.g. local Ollama) stay `None`. `Raw.extra["cost_source"]` is `"price_table"` when priced locally.

## 0.2.2 (2026-12-13)
- OpenAI-compatible backends keep content-block lists that carry `cache_control` or a non-text block, so
  Anthropic prompt-caching markers reach the provider on both `call` and `stream`. Plain strings and
  text-only blocks without `cache_control` are still joined into one string.

## 0.2.1 (2026-12-11)
- `default_max_tokens=None`: OpenAI-compatible backends then send no `max_tokens` (provider default);
  Anthropic still sends 16000.
- `call(..., raise_on_truncation=False)` returns a cut-off text answer with `stop_reason` set instead of
  raising (structured output still always raises).
- Refusal, finish reason and provider cost are only read when they have the right type (robust to mocks
  and odd provider payloads).

## 0.2.0 (2026-12-11)
- `LLM.stream(...)` -> `Stream`: iterate for text deltas, `.result` when done (usage, cost, model), `.text`
  to drain. Fallback models apply only before the first token; once text has been sent, errors raise.
  `raise_on_truncation=False` returns a cut-off stream with `stop_reason="max_tokens"` instead.
  Anthropic via `messages.stream()`; OpenAI-compatible via `stream=True` + `include_usage` (OpenRouter cost).
- Tool loops: pass `tools=` (and tool results in `messages`) to `call()` turn by turn; `result.response`
  is the provider's message and `result.stop_reason` is `tool_use` / `tool_calls`.

## 0.1.1 (2026-12-11)
- Anthropic backend turns on server-side refusal fallback (`fallbacks="default"`, beta
  `server-side-fallback-2026-07-01`) for Opus 5.5 / Opus 5 / Sonnet 5.5 / Fable 5.1-5.2 by default
  (`server_fallback=False` to opt out). Caller-supplied `betas`/`fallbacks` are passed through.

## 0.1.0 (2026-12-11)
- `LLM` / `LLM.from_env()`: one client for every app. Backend by config: `anthropic` (official SDK),
  `openrouter`, `openai`, `ollama` (OpenAI-compatible SDK).
- Every attempt is a naip-obs LLM span + `llm` event (tokens, cost, latency, errors).
- Policy: fallback models on retryable errors and refusals; `TruncatedResponse` on max_tokens (never parsed);
  structured output (Pydantic) validated, one retry, then `InvalidOutput`; `ModelUnavailable` when the chain
  is exhausted; naip-cost budget guard checked before, ledger recorded after (provider cost when reported).
