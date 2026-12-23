# naip-agent-kit

One model-driven tool loop for Nairn AI Projects apps, on a naip-llm `LLM` with the Anthropic or an
OpenAI-compatible backend; a tool registry that builds schemas and validates arguments; and an approval gate
for actions that leave the app. Design: [`docs/prd/72-naip-agent-kit.md`](../../docs/prd/72-naip-agent-kit.md).

```bash
uv add "naip-agent-kit>=0.4.0,<0.5"
```

## The loop

```python
from naip.agent_kit import Agent, Approvals, ToolRegistry
from naip.llm import LLM

tools = ToolRegistry()

@tools.tool
def search_work(query: str, label: str = "") -> str:
    """Semantic search across the work graph.

    Args:
        query: What to look for, in natural language.
        label: Optional node label to restrict the search.
    """
    return wg.call_tool("search_graph", {"query": query, "label": label})

@tools.tool(action="slack.dm", describe=lambda a: f"DM {a['name']}")
def send_dm(name: str, text: str) -> str:
    """Send a Slack DM. It is sent only after approval."""
    return send_team_dm(name, text)          # runs only from approvals.decide()

tools.add_provider_tool({"type": "web_search_20260209", "name": "web_search", "max_uses": 3})  # Anthropic only

approvals = Approvals(MyStore(), notify=post_approval_buttons, guarded={"slack.dm"})
agent = Agent(LLM.from_env(), tools, approvals=approvals, purpose="chat model call", max_steps=15, effort="medium")
result = agent.run(messages, system=system)   # result.text, .stop, .steps, .calls, .messages, .container_id
```

- **Backends.** `llm.backend.name == "anthropic"` uses the Messages format (tool_use / tool_result blocks); any
  other name (`openrouter`, `openai`, `ollama`) uses chat completions (`tool_calls` / `tool` messages).
- **Steps.** `max_steps` (default 10) caps model calls. At the cap, `on_max_steps="stop"` returns the last text
  with `stop="max_steps"`; `"final_call"` makes one more call that can't use tools.
- **Errors go to the model, not the log.** An unknown tool, invalid JSON, non-object arguments or arguments that
  fail the schema give an error result naming the field (never the value); the tool doesn't run. A tool that
  raises gives `The tool failed (ValueError).`; the log gets the tool name and exception type only. Results are
  cut to `max_result_chars` (60,000).
- **Stops.** `stop` is `done`, `max_steps`, `refused` (naip-llm raised `Refused`) or `truncated` (`max_tokens` /
  `length`; no tool call from that response runs, and `text` holds what was written). Every call passes
  `raise_on_truncation=False`.
- **`pause_turn`** (Anthropic server tools) is sent back unchanged and counts as a step.
- **Code execution keeps one container per run** (Anthropic). Once a response names a `container`, every later
  call in the run, the final call included, passes `container=<its id>`, so the steps share the sandbox and its
  files. `result.container_id` reports it, for cleanup or a later call in the same container. A `container=`
  you pass yourself is sent on the first call and kept; if it's an object (e.g. one listing skills), the run's id
  is added to it. Each run starts without the previous run's container.
- **`fallback_without_tools=True`** turns a `naip.llm.ModelUnavailable` into one call without tools.
  `BudgetExceeded`, `Refused`, `TruncatedResponse` and anything else are not covered.
- **`finalize(messages)`** writes the reply (a string or an iterator of text) once the model stops calling
  tools, for an app that writes its final reply on another route. It gets the messages after the last tool round,
  without the reply the model just wrote, so it can call a model on them. For a hook that summarises the run,
  `finalize_sees_reply=True` also passes that reply (as the last message) when the run ends with `stop="done"`;
  at `max_steps` the messages end with the tool results either way. `result.messages` ends with finalize's text.
- **`**call_kwargs`** (`max_tokens`, `effort`, `model`, ...) go to every `llm.call` / `llm.stream`.
- A call "without tools" leaves `tools` out on the OpenAI shape. On Anthropic it keeps the tool definitions and
  sends `tool_choice={"type": "none"}`, because a conversation holding tool blocks still declares its tools.

### Streaming

```python
for event in agent.stream(messages, system=system):
    match event:
        case ServerToolFinished(name, block_type, ok): ...   # e.g. "bash_code_execution", a server tool result
        case ToolStarted(name): ...
        case ToolFinished(name, ok, approval_id): ...
        case str() as delta: send(delta)
        case Done(result): ...
```

`ServerToolFinished` comes once per server tool result block in a response (`bash_code_execution_tool_result`,
`text_editor_code_execution_tool_result`, `web_search_tool_result`, `web_fetch_tool_result`, ...), in order and
before that step's other events. `ok` is false when the block's content is an error object; a command that ran
and exited non-zero is still `ok`. The event never carries the block's content; the blocks stay in
`result.messages`. Client tools still get `ToolStarted` / `ToolFinished`.

Steps that offer tools always go through `llm.call`: naip-llm's OpenAI stream drops tool-call deltas. So text
streams in deltas only from `finalize`, `"final_call"` or `fallback_without_tools`; when the model ends on its
own, its reply arrives as one chunk. `Done.result` equals what `run()` returns for the same responses.

## Tools

- `@tools.tool` (bare or with options) builds the JSON schema from type hints and a Google-style `Args:`
  docstring, or takes `parameters=` (arguments are still checked against the signature). Extra arguments are
  rejected unless the function takes `**kwargs`.
- A keyword-only `ctx` parameter gets `run(..., ctx=...)` and is left out of the schema.
- `available=lambda ctx: ...` hides a tool for one run.
- `tools.add(Tool(...))` registers a prebuilt tool; a duplicate name raises.
- `tools.specs("anthropic" | "openai", ctx)` renders the definitions. `specs("openai")` raises when a provider
  tool is registered, and so does `Agent(...)` on an OpenAI-shaped `LLM`.

## MCP servers (unreleased)

`naip.agent_kit.mcp` puts an allowlist of an MCP server's tools in a registry. Standard library only.

```python
from naip.agent_kit.mcp import MCPClient, MCPError, add_mcp_tools, schema_pin

client = MCPClient(url, headers={"Authorization": f"Bearer {token}"}, timeout=60.0, name="app")
added = add_mcp_tools(
    tools, client,
    allow={"search": "Search the pages shared with the app. Args: query."},  # server name -> your description
    prefix="notes_",                          # registered as notes_search
    available=lambda ctx: ctx.notes_enabled,
    max_result_chars=20_000,
    pin={"search": "sha256:..."},             # optional: schema_pin(tool["inputSchema"]) when you reviewed it
    action={"create_page": "notes.create"},   # needed for a write-annotated tool; it is then guarded
)
client.list_tools()                           # the server's tool dicts
client.call_tool("search", {"query": "q3"})   # MCPResult(text, structured, is_error)
```

- **`MCPClient`** speaks Streamable HTTP, protocol `2025-06-18`. It opens one session for all threads and sends
  `Mcp-Session-Id` and `MCP-Protocol-Version` on later calls. It accepts a JSON or SSE body and reopens an expired
  session once on HTTP 404. `MCPError.kind` is a fixed label (`unauthorized`, `http_500`, `rpc_error`,
  `network`, `bad_response`, `session_expired`). Messages never hold the headers, the token or the URL. Pass
  `post=` to replace the network in tests.
- **Redirects aren't followed.** urllib would turn the POST into a GET to the new host with your `Authorization`
  header, so a 3xx raises `MCPError("http_<status>")` instead. A response body over `MAX_BODY_BYTES` (8 MiB)
  raises `bad_response` before it's read in full.
- **Only `allow`ed tools are registered, with your description.** There is no "register everything" mode.
- **No server text reaches the tool list.** `parameters` keep only `type`, `properties` (names and their
  schemas), `required`, `items`, `enum`, `minimum`/`maximum` and `additionalProperties: false`. Every other key
  is dropped at every level. A tool is skipped, and logged by name, in these cases: a property name that isn't
  an identifier, a string `enum` value outside `^[A-Za-z0-9_.-]{1,40}$`, a `pin` that doesn't match, a tool the
  server doesn't list, or a tool annotated `readOnlyHint: false` or `destructiveHint: true` without an `action`
  entry.
- **Pins** hash the rebuilt schema, so wording changes don't move them. An added, renamed or retyped property does.
- **Calls.** Arguments outside `properties` or missing a `required` key raise `MCPArgumentError` before the
  server is called. A result with `isError` raises `MCPToolError`. In the loop the model sees `The tool failed
  (MCPArgumentError).` and the like. Otherwise the tool returns the text blocks, or `structuredContent` as JSON
  when there is no text, cut to `max_result_chars`.

## Approvals

A tool registered with `action="..."` is guarded when the action is in `guarded` or `always_guarded`. The loop
never runs a guarded tool: it calls `approvals.request()` and tells the model the action is pending. A tool
with an `action` and no gate configured refuses.

```python
approvals = Approvals(store, notify=push, check=outbound_check,             # check: reason to refuse, or None
                      guarded=settings.approval_required_actions, always_guarded={"improvements.file"},
                      notify_outcome=push_outcome, ttl_s=24 * 3600)

approvals.request("email.send", payload, tool="send_email", description="Email Ana")   # also usable from a tool
# after the app has authenticated the decision (Slack signature, signed link):
approvals.decide(approval_id, "approve", run=lambda p: tools.run_approved(p, ctx=build_ctx(p.user)))
```

- `request()` runs `check` first: a reason refuses the action, stores nothing and doesn't notify. Otherwise it
  stores a `Pending` that expires after `ttl_s` and calls `notify` once. If `notify` raises, the record is
  closed as `failed` (detail `NotifyFailed`) and the exception is re-raised: the loop tells the model the tool
  failed, and a later `decide()` on that id returns `already_handled`, even if the buttons did arrive.
- `decide()` claims the record atomically through the store and returns `{"status": ...}`: `executed` (with
  `result`), `failed` (with `error`, the exception type), `rejected`, `expired`, `already_handled` or
  `not_found`. The action runs at most once. An expired record is marked `expired` by the claim that finds it.
- A record left in `processing` by a crash stays there. The kit never retries it.
- The store is the app's: implement `ApprovalStore` (`create`, `claim`, `finish`). `claim(id, now)` must be atomic:
  pending and unexpired → `processing` (`Claim(pending, "claimed")`), pending and expired → `expired`
  (`Claim(pending, "expired")`), any other status → `Claim(None, "already_handled")`, unknown →
  `Claim(None, "not_found")`. `MemoryStore` does this behind a lock, for tests and local runs.

## Tracing and events

One naip-obs `step` span named `agent` per run (purpose, steps, tool calls, stop) and one `tool` span per call,
named after the tool; model calls are traced by naip-llm. A call to a name the run didn't offer (unregistered, or
hidden by `available`) is model output, so its span and `tool` event are named `unknown_tool` instead; the error
result the model gets and the `CallRecord` keep the name it used. Arguments and results go on spans only when naip-obs payload capture is on
(`NAIP_CAPTURE_PAYLOADS`). A failed call raises `ToolCallFailed` inside its span, carrying only the kind
(`ValueError`, `InvalidArguments`, `UnknownTool`, ...), so the span and the `tool` event show an error without
the exception text.

Each approval transition emits one `approval` event: `action`, `status` (`requested`, `refused`, `approved`,
`rejected`, `executed`, `failed`, `expired`) and `seconds_to_decision` (decisions only). Never the payload.

## Testing

```python
from naip.agent_kit.testing import Call, FakeLLM, Reply

llm = FakeLLM([Reply(calls=[Call("search_work", {"query": "q3"})]), Reply("Found it.")], backend="openai")
result = Agent(llm, tools).run([{"role": "user", "content": "..."}])
assert llm.requests[0]["tools"]          # every request the loop made
```

`FakeLLM` is a real `LLM` over a scripted backend, so naip-llm's refusal and truncation rules apply. Put an
exception in the script (`ModelUnavailable(...)`) to have that call raise it.

On the Anthropic shape a reply can also carry server tool blocks and a container, to test a code-execution run
offline:

```python
from naip.agent_kit.testing import ServerCall

bash = ServerCall("bash_code_execution", "bash_code_execution_tool_result")      # ok=False for an error result
llm = FakeLLM([Reply("Ran it.", [Call("save", {})], server=[bash], container="c1"), Reply("Done.")])
result = Agent(llm, tools).run(messages)
assert llm.requests[1]["extra"]["container"] == "c1" and result.container_id == "c1"
```
