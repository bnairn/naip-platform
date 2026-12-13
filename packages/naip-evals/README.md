# naip-evals

Regression and policy checks for Nairn AI Projects. A case runs a target (or a recorded response), applies
checks, and returns a report pytest can fail the build with. No network and no API spend unless you pass a judge.

```bash
uv add --dev "naip-evals @ https://github.com/bnairn/naip-platform/archive/refs/tags/naip-evals-v0.1.0.tar.gz#subdirectory=packages/naip-evals"
```

## pytest

```python
from naip.evals import Contains, EvalCase, EvalSuite, HasCacheControl, MaxCostUsd, ModelAllowed

def send(payload):
    return app.reply(payload)   # a naip.llm.Result, a dict, or the outgoing request

report = EvalSuite([
    EvalCase("cache", input=payload, target=send, tags=["cache"],
             checks=[HasCacheControl(cache_type="ephemeral")]),
    EvalCase("policy", input=payload, target=send, tags=["privacy"],
             checks=[ModelAllowed(["claude-haiku-4-5"]), MaxCostUsd(0.05), Contains("ok")]),
]).run(tags=["cache", "privacy"])
report.assert_passed()          # AssertionError carries report.to_markdown()
```

`run_suite` / `EvalSuite.run` drive an async target when no event loop is running. Inside a loop, `await suite.run_async()`.
A target that raises becomes a failed case; later cases still run unless `fail_fast=True`. A tag filter that matches
nothing fails closed.

Pass `response=` instead of `target=` to grade a recorded trace. Checks read a `naip.llm.Result`, a `naip.cost.Usage`,
or a dict with the same fields (`text`, `model`, `tried`, `usage`, `cost_usd`, `tool_calls`).

The report rolls up pass/fail, latency, cost and tokens (`to_dict()`, `to_json()`, `to_markdown()`). It does not copy
prompt text. Failed checks quote the assertion and, for output checks, a short excerpt.

## Checks

| Check | Fails when |
|---|---|
| `HasCacheControl` | the outgoing request has no `cache_control` block (a flattened string cannot carry one) |
| `CacheControlPreserved` | a `cache_control` block on the case input is missing from the outgoing request |
| `HasCacheHit` | usage is missing, or cache-read tokens are 0 |
| `ModelAllowed` / `ModelForbidden` | the served model or the fallback list leaves the allow set / enters the deny set |
| `NoPayloadLeakage` | a forbidden string appears in the output or telemetry (the request is not scanned) |
| `MaxCostUsd` / `MaxTokens` / `MaxLatencyMs` | over the limit, or cost / usage is missing |
| `Contains` / `NotContains` / `MatchesRegex` / `ValidJson` | the output text misses the assertion. `ValidJson` accepts `Result.parsed` |
| `ToolCalled` / `ToolNotCalled` | tool name or argument subset / predicate does not match |
| `CustomCheck` / `LLMJudgeCheck` | your predicate or judge says no. `judge=` is a callable; `llm=` is a `naip.llm.LLM` |

`ModelAllowed` reads `model`, `tried` and `fallback_models` from the result, the recorded request, and
`case.metadata`, so a fallback that was not called this turn still counts. `include_fallbacks=False` checks
only the model that answered.

## Recording

`RecordingBackend` is a `naip.llm` backend. `RecordingClient` stands in for the provider SDK, which is the
payload `HasCacheControl` should see: `OpenAIBackend` prepares messages before `chat.completions.create`, and
that is where a `cache_control` block can be flattened (companion#133).

```python
from naip.evals import EvalCase, EvalSuite, HasCacheControl, CacheControlPreserved, RecordingClient
from naip.llm import LLM, OpenAIBackend

client = RecordingClient(text="ok")
llm = LLM(OpenAIBackend(client, name="openrouter"), "anthropic/claude-haiku-4-5")

def send(payload):
    return llm.call("chat", system=payload["system"], messages=payload["messages"])

EvalSuite([
    EvalCase("cache", input=payload, target=send, recorder=client,
             checks=[HasCacheControl(cache_type="ephemeral"), CacheControlPreserved()]),
]).run().assert_passed()
```

`Recording().wrap(fn)` records a prompt builder the same way. Script a `RecordingBackend` or `RecordingClient`
with a string, a dict (`text`, `usage`, `cost_usd`, `tool_calls`), or an exception to raise.
