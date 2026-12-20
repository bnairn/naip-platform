# naip-agent-kit changelog

## Unreleased
- `naip.agent_kit.__version__` is `"0.1.1"`, matching the package version. The 0.1.1 release still reported
  `"0.1.0"` (#115).
- New `Agent(..., finalize_sees_reply=True)`: when the model ends the run with a reply and no tool calls,
  `finalize` gets the messages with that reply appended, so a hook that summarises the run sees the answer
  (#121). Until now it was dropped. The default (`False`) keeps 0.1.1's behaviour: the messages end with the last
  tool results, for a hook that calls a model to write the reply. At `max_steps` there is no such reply. Setting it
  without `finalize` raises `ValueError`.

## 0.1.1 (2026-12-17)
- A call to a tool name the run didn't offer (unregistered, or hidden by `available`) now opens its `tool` span,
  and so its `tool` event, as `unknown_tool` instead of the name the model generated (#97). The model's
  `Unknown tool: <name>.` result, `CallRecord.name` and `ToolStarted`/`ToolFinished` keep the real name.

## 0.1.0 (2026-12-16)
- New package (#72, PRD `docs/prd/72-naip-agent-kit.md`; built in #85): one model-driven tool loop, a tool registry
  and an approval gate for apps that call models through naip-llm. Depends on `naip-llm>=0.3.0`,
  `naip-obs>=0.6.0` and `pydantic>=2.7`; no other third-party dependency (`openai` is not imported).
- `Agent(llm, tools, ...)`: `run()` returns an `AgentResult` (`text`, `stop`, `steps`, `calls`, `messages`);
  `stream()` yields `ToolStarted`, `ToolFinished`, text deltas and `Done`. The wire format follows
  `llm.backend.name`: `"anthropic"` is the Messages shape, any other name the OpenAI chat-completions shape.
  Every step that offers tools goes through `llm.call`; only `finalize` or a final call without tools streams.
- Loop behaviour: one turn's tool results go back in one user message (Anthropic) or consecutive `tool` messages
  (OpenAI); an unknown tool, invalid JSON, non-object arguments or a schema failure give an error result naming the
  field, never the value; a tool that raises gives `The tool failed (<ExceptionType>).`; results are cut to
  `max_result_chars` (60,000); `pause_turn` is sent back unchanged and counts as a step; a refusal or truncation
  ends the run with `stop="refused"` / `"truncated"`. `max_steps=10`, `on_max_steps="stop"` or `"final_call"`,
  `fallback_without_tools` (covers `ModelUnavailable` only) and a `finalize` hook.
- `ToolRegistry`: `@tools.tool` builds the JSON schema from type hints and an `Args:` docstring (or takes
  `parameters=`), validates arguments with pydantic, passes the run's context to a keyword-only `ctx`, hides tools
  whose `available(ctx)` is false, and renders `specs("anthropic")` / `specs("openai")`. `add_provider_tool()`
  passes a server tool through on the Anthropic backend; `specs("openai")` and `Agent(...)` on an OpenAI-shaped
  LLM raise when one is registered. `run_approved(pending, ctx=...)` runs an approved action.
- `naip.agent_kit.approvals`: `Approvals` (`request`, `decide`, `needs_approval`, `guarded` and
  `always_guarded` actions, a `check` hook that refuses before anything is stored, `notify` and
  `notify_outcome`, 24 h expiry), the `ApprovalStore` protocol with an atomic `claim()`, and `MemoryStore`.
  A guarded tool never runs inside the loop; with no gate configured it refuses. If `notify` raises, the
  request is closed as failed before the error propagates, so it can't be approved later.
- Tracing: one naip-obs `step` span per run and a `tool` span per call; arguments and results go on spans only
  when naip-obs payload capture is on. A new content-free `approval` event (`action`, `status`,
  `seconds_to_decision`) for each approval transition.
- `naip.agent_kit.testing.FakeLLM`: a real naip-llm `LLM` over a scripted backend, in either shape, that records
  every request.
