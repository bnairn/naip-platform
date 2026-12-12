# Changelog

## 0.1.0 (2026-12-11)
- `LLM` / `LLM.from_env()`: one client for every app. Backend by config: `anthropic` (official SDK),
  `openrouter`, `openai`, `ollama` (OpenAI-compatible SDK).
- Every attempt is a naip-obs LLM span + `llm` event (tokens, cost, latency, errors).
- Policy: fallback models on retryable errors and refusals; `TruncatedResponse` on max_tokens (never parsed);
  structured output (Pydantic) validated, one retry, then `InvalidOutput`; `ModelUnavailable` when the chain
  is exhausted; naip-cost budget guard checked before, ledger recorded after (provider cost when reported).
