# naip-agent-kit changelog

## 0.4.0 (2026-12-23)
- New `naip.agent_kit.mcp` (#135), standard library only: `MCPClient(url, headers=, timeout=, name=, post=)`
  talks to an MCP server over Streamable HTTP (protocol `2025-06-18`). It opens one session for all threads,
  sends `Mcp-Session-Id` and `MCP-Protocol-Version` on later calls, reads a JSON or SSE body, and reopens an
  expired session once on HTTP 404. `list_tools()` returns the server's tool dicts. `call_tool(name, args)`
  returns `MCPResult(text, structured, is_error)`. `MCPError` (with a `kind`) never carries the headers or the
  token. `post=` replaces the network in tests. Redirects aren't followed (a 3xx raises
  `MCPError("http_<status>")`, so the token never goes to another host), and a body over `MAX_BODY_BYTES`
  (8 MiB) raises `bad_response`.
- New `add_mcp_tools(registry, client, allow={server name: app description}, prefix=, available=,
  max_result_chars=20_000, pin=, action=, describe=)` registers only the allowlisted tools, with the app's
  descriptions. `parameters` are rebuilt from structural keys only (`type`, `properties`, `required`,
  `items`, `enum`, `minimum`/`maximum`, `additionalProperties: false`), so no server-written text reaches
  the tool list. A tool is skipped and logged by name when the server doesn't list it, when it has a
  property name that isn't an identifier or a free-text `enum` value, when its `pin` (`schema_pin()`, a
  sha256 of the rebuilt schema) doesn't match, or when it's annotated `readOnlyHint: false` /
  `destructiveHint: true` without an `action=` entry. Arguments outside `properties` or missing a `required`
  key raise `MCPArgumentError` before the server is called. A result with `isError` raises `MCPToolError`.
  The model sees `The tool failed (<type>).` for both.

## 0.3.0 (2026-12-22)
- Anthropic code execution keeps one container across a run's steps (#131). Once a response names a
  `container`, every later `llm.call` / `llm.stream` in the run, the final call included, passes
  `container=<its id>`; before, step 2 onwards got a fresh sandbox without the files step 1 wrote. A
  `container=` passed in `call_kwargs` is kept (an object keeps its other fields and gains the id). New
  `AgentResult.container_id` (default `None`). The OpenAI wire is unchanged.
- New `ServerToolFinished(name, block_type, ok)` event from `stream()`, one per server tool result block in a
  response (`bash_code_execution_tool_result`, `text_editor_code_execution_tool_result`, `web_search_tool_result`,
  `web_fetch_tool_result`, ...), in order and before that step's other events. `ok` is false when the content is
  an error object. The content never goes on the event, a span or a log.
- `FakeLLM`: `Reply(server=[ServerCall(...)], container="c1")` scripts server tool blocks and a container on the
  Anthropic shape; on any other shape the script is refused with `ValueError`.

## 0.2.0 (2026-12-20)
- `naip.agent_kit.__version__` matches the package version. The 0.1.1 release still reported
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
