# naip-evals changelog

## 0.1.1 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links. No code change.

## 0.1.0 (2026-12-13)
- `EvalCase` / `EvalSuite` / `run_suite` / `run_suite_async`: sync and async targets, recorded responses,
  tag filters, fail-fast. Target exceptions become failed cases. `SuiteReport.assert_passed()` raises
  `AssertionError` with a markdown report for pytest CI gates. Reports have `to_dict()`, `to_json()` and
  `to_markdown()` with pass/fail counts and latency, cost and token rollups. An empty selection fails closed.
- Checks for the regressions NAIP apps hit: `HasCacheControl` and `CacheControlPreserved` (a flattened
  prompt drops `cache_control`, as in companion#133), `HasCacheHit`, `ModelAllowed` / `ModelForbidden`
  (served model and fallback list), `NoPayloadLeakage`, `MaxCostUsd`, `MaxTokens`, `MaxLatencyMs`,
  `Contains`, `NotContains`, `MatchesRegex`, `ValidJson`, `ToolCalled` / `ToolNotCalled`.
- `CustomCheck` and `LLMJudgeCheck`: plug in a predicate or a `naip.llm` client. The harness never calls
  a model unless the app passes one.
- `Recording`, `RecordingBackend` and `RecordingClient`: offline stand-ins for a prompt builder, a
  `naip.llm` backend, and the Anthropic / OpenAI SDK, so CI can assert on the outgoing payload with no spend.
- No required dependencies. Token counts and cost use `naip-cost` when it is installed, and the same usage
  fields when it is not. Works with `naip.llm.Result` / `Raw`, `naip.cost.Usage`, and plain dicts.
