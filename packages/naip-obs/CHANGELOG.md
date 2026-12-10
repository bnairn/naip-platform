# naip-obs changelog

## 0.1.0 (2026-12-10)
- `configure()`: env-aware logging (JSON in the cloud, with trace ids) and OpenTelemetry tracing.
- `RunContext` plus module-level `tool()`, `step()`, `llm()` spans; errors marked and re-raised.
- `LLMCall.record_usage()` for Anthropic/OpenAI usage: tokens, cache tokens, cost (dated price table).
- Langfuse sink over OTLP (verified against Langfuse Cloud), generic OTLP, stdout, or none.
- Privacy-first: no prompt/response text unless `NAIP_CAPTURE_PAYLOADS=true`.
