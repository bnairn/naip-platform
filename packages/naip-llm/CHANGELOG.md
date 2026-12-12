# Changelog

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
