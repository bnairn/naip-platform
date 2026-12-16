Issue: bnairn/naip-platform#72

# naip-agent-kit 0.1.0: one tool loop, tool registry and approval gate

Status: proposed. Bryan merging this file approves it; the planner then splits it into build issues.

## Need

Two apps run their own model-driven tool loop, keep their own tool registry and have their own approval gate
for actions that leave the app. Both already call models through naip-llm, but on different backends, and
neither loop is shared.

| App (by shape) | Tool loop today | Tool registry today | Approval gate today |
|---|---|---|---|
| **A: a Slack chat agent** (Cloud Run, Anthropic backend) | A ~70-line `tool_loop` plus block helpers in a 487-line chat module. Step cap 15. Reads Anthropic content blocks, sends a `pause_turn` (server-side web search) straight back, answers an unknown tool with `is_error`, gives the model only the exception type when a tool fails, and truncates results at 60,000 characters. It has a `stop_reason == "refusal"` branch for a canned reply, but that branch never runs: naip-llm has already raised `Refused`, which goes up to the caller. | 15 client tools defined with the Anthropic SDK's `@beta_tool` decorator, plus one server tool (web search) as a dict. Each tool is wrapped by hand in a naip-obs `tool()` span. | A 344-line action module: about 150 lines of queue (`proposed → approved → executed`, plus `rejected` and `failed`), a per-kind "needs approval" map, an audit log of why and what was seen, and about 150 lines of executors. Bryan approves with Slack Approve/Reject buttons. The queue is one JSON blob in a storage bucket, read, changed and written back with no precondition, and a proposal never expires. |
| **B: a chat assistant API** (FastAPI + Neo4j, OpenAI-compatible backend) | Two near-copies, `run_agent_loop` (~110 lines) and `run_agent_loop_stream` (~120 lines), plus fallbacks (~30). Step cap 6. Reads OpenAI `tool_calls`. If a model call fails it makes one call without tools, and it does the same when the cap is hit. The streaming copy yields `tool_start`/`tool_result` events and can hand the final reply to a different model route. | A skill system: a 130-line base (each skill holds OpenAI function schemas and an `is_available(ctx)` check, and a loader routes a function name to its skill) over 16 skill modules. A 187-line registry for actions that change data (per-tool enable flag, dry-run, confirm, redacted audit log). An older ~340-line `if` chain executor is still in the main module, and only a test calls it. | A 223-line approval service. A configurable set of guarded `(tool, action)` pairs plus one that is always guarded. A content check that refuses some outbound text before it is queued. The pending action is stored encrypted in the app's database. Bryan gets a push notification with signed, single-use Approve/Reject links that expire after 24 h. An atomic claim makes a second tap a no-op, and the outcome is pushed back. |

The other three in-scope apps don't run a loop. The work-graph service and the digital twin serve tools over
MCP to other clients; the twin's planned agent layer is hosted Aura Agents, not Python code it runs. The
flight-tracking app makes no tool calls.

**Duplicated code:** about 300 lines of loop code (one in A, two drifting copies in B) and two approval state
machines of about 100 lines each. They already drift. B's sync loop replaces non-object arguments with `{}`
and its streaming copy doesn't. B's streaming loop decides a tool succeeded if `"error"` isn't in the first 50
characters of the result.

**What each app lacks that the other has:**

- A traces every tool call as a naip-obs span. B logs the argument keys and records no span, so its tool calls
  are missing from the traces and from the `tool` events naip-obs emits.
- B's gate claims atomically and expires requests. In A, two Approve clicks handled at the same time can both
  pass the status check and both run the action (one DM sent twice, say), because the blob is rewritten
  without a precondition. A proposal from last week can still be approved today.
- A gives the model only the exception type. Some of B's tools return the exception text to the model.

Both apps would use the package in their next migration, which meets the bar of two or more apps.

**What weakens the case.** Each loop is short and both work today. Most of the code that stays in the apps is
app-specific: A's executors and Slack buttons, B's encrypted store, push notification and content check. The
shared part is the loop (with an adapter for each of the two wire formats), a tool registry, and the approval
state machine with its claim and expiry rules. The main gain is consistency in the code that decides whether an
outbound action runs, not lines saved. Both migrations touch an approval path, so each needs Bryan.

**Why not an existing loop.** The Anthropic SDK's tool runner and Managed Agents are Anthropic-only, and app B
routes to non-Anthropic models through an OpenAI-compatible backend. Managed Agents would also move the loop and
the tools' credentials off the apps' own infrastructure. Agent frameworks (LangGraph and others) bring a large
dependency for about 150 lines of loop. Neither app uses one now.

## Problem

- Each app writes its own loop for one provider's wire format, with its own step cap, error handling and
  truncation. B maintains two copies that already disagree.
- Tool definitions take three forms: an Anthropic beta decorator, hand-written OpenAI schemas, and an action
  registry beside them. None validates the model's arguments against the schema before running the tool.
- The gate that decides whether an email, a DM or a calendar change happens is written twice, with different
  guarantees: atomic and expiring in one app, neither in the other.
- Only one app traces its tool calls.

## Goals

1. **One loop for both backends:** `Agent.run()` returns the final text plus what happened, and
   `Agent.stream()` yields tool events and text deltas. Both run on a naip-llm `LLM` whose backend is
   Anthropic or OpenAI-compatible, and the kit renders tools and reads tool calls in that backend's format.
   - Every step that offers tools goes through `llm.call`, in `run()` and `stream()` alike. naip-llm's
     `OpenAIBackend.stream` keeps only `delta.content`, drops `delta.tool_calls` and returns no `response`, so a
     streamed step can't show a tool call on that backend. `stream()` yields `ToolStarted`/`ToolFinished` between
     those calls. It streams text (through `llm.stream`) only from `finalize` or from a final call made without
     tools (`on_max_steps="final_call"`, `fallback_without_tools`). When the model ends on its own, the final
     text comes from that last `llm.call` and is yielded as one chunk. This is app B's behaviour today: its tool
     rounds are non-streamed and only `_stream_final_response` streams. True token streaming of every step needs
     a naip-llm change and is out of scope for 0.1.0 (open question 1).
   - All of one turn's tool results go back in one message (Anthropic) or one run of consecutive `tool`
     messages (OpenAI).
   - Unknown tool, invalid JSON, non-object arguments or arguments that fail the schema: the tool doesn't run,
     and the model gets an error result naming the problem (field names, not values). On Anthropic this sets
     `is_error`.
   - A tool that raises: the model gets `The tool failed (<ExceptionType>).`, and the log gets the tool name and
     exception type only.
   - Results are cut to `max_result_chars` (default 60,000).
   - `pause_turn` is sent back as-is and counts as a step.
   - A refusal or truncation ends the run with `stop="refused"` or `stop="truncated"`, never a crash. naip-llm
     reports both as exceptions, not as a `stop_reason`: `LLM.call` raises `Refused` once every model in the
     fallback chain has declined, and raises `TruncatedResponse` at `max_tokens` unless
     `raise_on_truncation=False`. So the kit catches `Refused` to get `stop="refused"`, and passes
     `raise_on_truncation=False` and reads `Result.stop_reason` (`max_tokens` on Anthropic, `length` on
     OpenAI) to get `stop="truncated"`, keeping the text so far. Tool calls in a truncated response may be
     incomplete, so none of them run.
   - At `max_steps`: `on_max_steps="final_call"` makes one more call without tools (B's behaviour), and
     `"stop"` returns the last text (A's behaviour).
   - `fallback_without_tools=True` turns a failed model call into one call without tools (B). It covers
     `naip.llm.ModelUnavailable` only, which naip-llm raises after it has already tried every fallback model.
     It doesn't cover `naip.cost.BudgetExceeded` (the next call would raise it again), `Refused` or
     `TruncatedResponse` (both handled above). Those, and any other exception, propagate. The default is to
     raise.
   - A `finalize` hook gets the messages after the last tool round and returns the reply, as text or an
     iterator of text. This is for an app that writes its final reply on a different route.
2. **A tool registry:**
   - `@registry.tool` builds the JSON schema from type hints and a Google-style `Args:` docstring (pydantic,
     which naip-llm already depends on), or takes an explicit schema.
   - `available(ctx)` hides a tool for one run (B's "Google not connected").
   - A keyword-only `ctx` parameter receives the run's context and is left out of the schema.
   - `add_provider_tool()` passes a server tool dict through (A's web search) on the Anthropic backend. A
     `ToolRegistry` doesn't know its backend (that comes with the `LLM` given to `Agent`), so registration
     always succeeds. The refusal happens later, in two places: `specs("openai")` raises if the registry holds a
     provider tool, and `Agent.__init__` raises when the `LLM`'s backend isn't an `AnthropicBackend` and the
     registry holds one, so a misconfigured agent fails at startup, not on its first message.
3. **An approval gate that fails closed:**
   - A tool registered with `action="<name>"` is guarded when that action is in the gate's `guarded` set or
     `always_guarded`. When the model calls a guarded tool, the loop never runs it. It calls
     `approvals.request()` and gives the model the pending status: nothing happens until approved.
   - A guarded tool with no gate configured refuses. It never runs.
   - `Approvals.request()` runs the app's `check` hook first. A reason from the hook refuses the action, and
     nothing is stored. Otherwise it stores a `Pending` record with an expiry through the app's store and calls
     the app's `notify`.
   - `Approvals.decide(id, decision, run=...)` takes the decision after the app has authenticated it (a Slack
     request signature, a signed link). It claims atomically through the store, rejects an expired request,
     runs the action once on approve, records `executed`/`failed`/`rejected`, and calls `notify_outcome`.
   - `claim()` returns why it didn't claim, not just `None`: `decide()` must tell `expired` from
     `already_handled`. An expired request is written back as `expired` by the claim that finds it (only from
     `pending`, under the same atomic condition), so it can't be claimed later and the `approval` event fires once.
     A request unknown to the store returns `not_found`.
   - A record left in `processing` by a crash between claim and finish stays there: the action is never run
     twice, and never run at all without a new request. That fails closed. Clearing such records is the app's
     choice; the kit doesn't retry.
   - A guarded tool runs from the stored payload, outside the run that queued it. `ToolRegistry.run_approved(
     pending, ctx=...)` passes `ctx` to a tool with a keyword-only `ctx` parameter. The app rebuilds `ctx` from
     `pending.user` at decision time (B's per-user Google tools need this). A guarded tool whose `ctx` has no
     default and gets none raises before it runs, and `decide()` records `failed`.
   - The gate can be used without the loop: B's skills call `request()` from inside a tool.
4. **Content-free tracing by default:** one naip-obs `step` span per run (purpose, steps, tool count, stop
   reason), a naip-obs `tool` span per tool call, and model calls traced by naip-llm as now. Tool arguments,
   results and approval payloads are never logged or traced unless `NAIP_CAPTURE_PAYLOADS` is on. Each approval
   transition emits an `approval` event (open question 3).
5. **Testable offline:** a `FakeLLM` helper scripts a sequence of Anthropic-shaped or OpenAI-shaped responses,
   so apps can test their own tool wiring without a model.

## Non-goals

- **No Slack, push-notification, bucket or Neo4j code.** Apps keep their transport (buttons, links), their store
  and their executors. The package defines the store and notifier interfaces and ships an in-memory store for
  tests (open question 2).
- **No link signing.** Only app B uses signed links; it keeps its signer and calls `decide()` after checking the
  signature.
- **No wrapping of the Anthropic tool runner, Managed Agents, the Claude Agent SDK or an agent framework** (see
  "Why not an existing loop").
- **No memory, planning, sub-agents or multi-agent coordination.** agent-memory (#71) was judged "not yet".
- **No conversation history, prompt building or context compaction.** The caller passes messages in, as now.
- **No concurrent tool execution** in 0.1.0. Tools in one turn run in order. Neither app runs them in parallel
  today.
- **No async API.** Both callers are sync. B's streaming is a sync generator.
- **No MCP client.** A tool may call an MCP server itself, as app A's tools do now.
- **No template change.** Generated apps don't have an agent loop.

## Public API sketch

```python
# naip.agent_kit
@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict                         # JSON schema (object)
    fn: Callable[..., str | dict | list]     # dict/list results are JSON-encoded
    action: str | None = None                # set: guarded when the gate lists it
    available: Callable[[Any], bool] | None = None
    describe: Callable[[dict], str] | None = None   # one line for the approval request; default "<action>: <name>"

class ToolRegistry:
    def tool(self, fn=None, *, name=None, action=None, available=None, describe=None): ...  # decorator
    def add(self, tool: Tool) -> None: ...                 # raises on a duplicate name
    def add_provider_tool(self, spec: dict) -> None: ...   # e.g. {"type": "web_search_20260209", ...}
    def specs(self, backend: str, ctx: Any = None) -> list[dict]: ...   # "anthropic" or "openai"; "openai" raises
                                                                        # if a provider tool is registered
    def run_approved(self, pending: Pending, *, ctx: Any = None) -> Any: ...   # runs the tool for an approved
                                                                               # Pending; ctx rebuilt by the app

@dataclass
class CallRecord:
    name: str
    ok: bool
    seconds: float
    approval_id: str | None = None      # set when the call was queued instead of run
    arguments: dict | None = None       # returned in memory only; never logged or traced by default
    result: str | None = None

@dataclass
class AgentResult:
    text: str
    stop: Literal["done", "max_steps", "refused", "truncated"]
    steps: int
    calls: list[CallRecord]
    messages: list                      # the conversation including tool turns, in the backend's format

@dataclass(frozen=True)
class ToolStarted:  name: str
@dataclass(frozen=True)
class ToolFinished: name: str; ok: bool; approval_id: str | None
@dataclass(frozen=True)
class Done:         result: AgentResult
# Agent.stream() yields ToolStarted | ToolFinished | str (text deltas) | Done

class Agent:
    def __init__(self, llm: LLM, tools: ToolRegistry, *, approvals: Approvals | None = None,
                 purpose: str = "agent", max_steps: int = 10,
                 on_max_steps: Literal["final_call", "stop"] = "stop",
                 fallback_without_tools: bool = False, max_result_chars: int = 60_000,
                 finalize: Callable[[list], str | Iterator[str]] | None = None,
                 **call_kwargs): ...     # passed to llm.call (max_tokens, effort, ...)
    def run(self, messages: list, *, system=None, ctx: Any = None, user: str | None = None) -> AgentResult: ...
    def stream(self, messages: list, *, system=None, ctx: Any = None,
               user: str | None = None) -> Iterator[ToolStarted | ToolFinished | str | Done]: ...

# naip.agent_kit.approvals
@dataclass
class Pending:
    id: str
    action: str
    tool: str
    payload: dict
    description: str
    user: str | None
    created_at: float
    expires_at: float
    status: Literal["pending", "processing", "executed", "failed", "rejected", "expired"] = "pending"

@dataclass(frozen=True)
class Claim:
    pending: Pending | None             # set only when this call claimed it
    reason: Literal["claimed", "expired", "already_handled", "not_found"]

class ApprovalStore(Protocol):
    def create(self, pending: Pending) -> None: ...
    def claim(self, approval_id: str, now: float) -> Claim: ...
        # atomic: pending and unexpired -> processing ("claimed");
        # pending and expired -> expired ("expired"); any other status -> "already_handled"
    def finish(self, approval_id: str, status: str, detail: str) -> None: ...

class MemoryStore(ApprovalStore): ...   # tests and local runs

class Approvals:
    def __init__(self, store: ApprovalStore, notify: Callable[[Pending], None], *,
                 guarded: Iterable[str] = (), always_guarded: Iterable[str] = (),
                 check: Callable[[str, dict], str | None] | None = None,   # reason to refuse, or None
                 notify_outcome: Callable[[Pending, str, str], None] | None = None,
                 ttl_s: int = 24 * 3600, clock: Callable[[], float] = time.time): ...
    def needs_approval(self, action: str) -> bool: ...
    def request(self, action: str, payload: dict, *, tool: str, description: str,
                user: str | None = None) -> dict: ...   # {"status": "pending_approval" | "refused", ...}
    def decide(self, approval_id: str, decision: Literal["approve", "reject"],
               run: Callable[[Pending], Any]) -> dict: ...
        # executed | failed | rejected | expired | already_handled | not_found

# naip.agent_kit.testing
class FakeLLM: ...   # scripted responses in either backend's shape; records every request
```

Usage (app A's shape: an Anthropic backend, Slack buttons, a bucket-backed store):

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
    """Send a Slack DM to a direct report. It is sent only after approval. ..."""
    return send_team_dm(name, text)          # runs only from approvals.decide()

tools.add_provider_tool({"type": "web_search_20260209", "name": "web_search", "max_uses": 3})
# web_search_20260209 needs Opus/Sonnet 4.6 or later (or Fable); older models and Vertex AI take web_search_20250305.
# The kit passes the dict through unchanged, so the app picks the version for its model.

approvals = Approvals(BucketStore(), notify=post_approval_buttons, guarded={"slack.dm", "calendar.change"})
agent = Agent(LLM.from_env(), tools, approvals=approvals, purpose="chat model call", max_steps=15, effort="medium")
result = agent.run(messages, system=system)

# In the Slack interaction handler, after Slack's request signature is verified:
approvals.decide(action_id, "approve", run=tools.run_approved)
```

App B's shape: `Agent(..., on_max_steps="final_call", fallback_without_tools=True, finalize=final_reply)`,
`agent.stream()` for the web client, and `Approvals(EncryptedStore(), notify=push, check=outbound_check,
guarded=settings.approval_required_actions, always_guarded={"improvements.file"})`. Its signed-link handler
rebuilds the user's context before running the action:
`approvals.decide(id, "approve", run=lambda p: tools.run_approved(p, ctx=build_ctx(p.user)))`.

## Dependencies

- **naip-llm** (`>=0.3.0`): every model call, with its tracing, cost, fallback models and budget. The kit reads
  `Result.response` and `Result.stop_reason` from `llm.call`, catches `Refused`, and uses `llm.stream` only for
  calls without tools, so it needs no naip-llm change (open question 1). `llm.stream` can't carry tool calls on
  the OpenAI-compatible backend (`OpenAIBackend.stream` drops `delta.tool_calls` and sets no `response`), which
  is why tool rounds are never streamed.
- **naip-obs**: `tool` and `step` spans, `events.emit` for the `approval` event, and `NAIP_CAPTURE_PAYLOADS`.
- **pydantic** (already a naip-llm dependency): building schemas from type hints and validating arguments.
- **No new third-party dependency.** The `anthropic` SDK comes through naip-llm. `openai` stays naip-llm's
  optional extra: the kit reads OpenAI-shaped responses as objects or dicts and doesn't import `openai`.

## Acceptance criteria

All tests offline, with `FakeLLM` returning scripted Anthropic-shaped and OpenAI-shaped responses. Every loop
test runs against both shapes.

- [ ] `naip-agent-kit` 0.1.0 in the workspace with README, CHANGELOG and tests; `scripts/verify.py` passes;
      coverage stays at or above the CI gate.
- [ ] Schema building: a function with `str`, `int`, `float`, `bool`, `list[str]`, `Literal[...]`, optional and
      defaulted parameters and an `Args:` docstring gives the expected JSON schema (snapshot). A keyword-only
      `ctx` is left out. Two tools with the same name raise.
- [ ] `specs("anthropic")` and `specs("openai")` render the same tools in each format. A tool whose `available`
      returns false is left out. A provider tool appears only in the Anthropic rendering: `specs("openai")`
      raises when one is registered, and so does `Agent(...)` built on an OpenAI-compatible `LLM` with such a
      registry.
- [ ] A turn with two tool calls runs both in order and returns both results in one user message (Anthropic) or
      two consecutive `tool` messages (OpenAI), each matched to its call id.
- [ ] Unknown tool, invalid JSON, non-object arguments and a schema failure each return an error result
      (`is_error` on Anthropic) without running the tool. The message names the field and not the value (a
      sentinel value never appears in the result or in captured logs).
- [ ] A tool that raises returns `The tool failed (ValueError).`. The exception text appears neither in the
      result nor in captured logs.
- [ ] A result over `max_result_chars` is cut to that length.
- [ ] `pause_turn` sends the assistant content back unchanged and counts as a step.
- [ ] A `Refused` raised by `llm.call` ends the run with `stop="refused"`. Every call goes out with
      `raise_on_truncation=False`, and a truncated `stop_reason` ends it with `stop="truncated"` and the text so
      far. Neither escapes as an exception.
- [ ] At `max_steps`, `"stop"` returns the last text with `stop="max_steps"`, and `"final_call"` makes exactly
      one more call with no tools.
- [ ] With `fallback_without_tools=True`, a `ModelUnavailable` is followed by one call without tools.
      `BudgetExceeded` and any other exception propagate with it on, and every error propagates with it off.
- [ ] `finalize` receives the messages after the last tool round, and its text (or streamed text) is the reply.
- [ ] `stream()` yields `ToolStarted`, then `ToolFinished` for each call, then text deltas, then `Done`. The
      `AgentResult` it carries is the same one `run()` returns for the same script.
- [ ] `stream()` on the OpenAI shape runs a tool round: the tool-calling step goes through `llm.call` (the fake
      records no `llm.stream` request offering tools), the tool runs, and the final text follows. With
      `finalize` or `"final_call"`, that final text comes through `llm.stream` in more than one delta.
- [ ] Guarded call: the tool function never runs during the loop, `request()` is called with the tool's
      arguments as the payload, and the model gets `pending_approval`. With no gate configured, the call returns
      an error and the function doesn't run.
- [ ] `request()`: a reason from `check` refuses the action, nothing is stored and `notify` isn't called.
      Otherwise one `Pending` with `expires_at = now + ttl_s` is stored and `notify` is called once.
- [ ] `decide()`: approve runs `run` once and finishes `executed`, and a `run` that raises finishes `failed`
      with the exception type. Reject finishes `rejected` without running. Past `expires_at`, it returns
      `expired`, runs nothing and leaves the record `expired`; a later `decide()` on it returns
      `already_handled`. An unknown id returns `not_found`. A second `decide()` on the same id returns
      `already_handled` and runs nothing, including when two threads call it at once against `MemoryStore`.
- [ ] `run_approved(pending, ctx=c)` passes `c` to a tool with a keyword-only `ctx`. Without `ctx`, such a tool
      whose `ctx` has no default doesn't run, and `decide()` finishes `failed`.
- [ ] `always_guarded` actions need approval whatever `guarded` says.
- [ ] Tracing: one `step` span per run and one `tool` span per call, with no argument or result attributes
      unless `NAIP_CAPTURE_PAYLOADS` is on. Each approval transition emits one content-free `approval` event
      (if open question 3 is accepted).
- [ ] No imports of FastAPI, Slack, LangChain or any agent framework. `openai` isn't imported.
- [ ] README.md lists naip-agent-kit in its package table and both install blocks. ARCHITECTURE.md gets a
      naip-agent-kit section, a dependency-table row and the `approval` event in the event schema.

## Rollout

1. **naip-agent-kit 0.1.0:** the package and its docs. A new package arrives with a version, so merging it is the
   release: the PR sets `version = "0.1.0"`, is labelled `needs-approval`, and Bryan merges it, as with
   naip-config (#32) and naip-neo4j (#33).
2. **App A (Slack chat agent):**
   - `tool_loop` and its block helpers become `Agent.run`, and the `@beta_tool` tools are registered with
     `ToolRegistry`.
   - The action queue keeps its executors, Slack buttons and audit log, but its state machine becomes
     `Approvals` over a bucket store. That store implements `claim` with a generation precondition, which ends
     the double-click race, and requests now expire. The race is live today and doesn't wait for this
     migration: bnairn/chief-of-staff#67 (`needs-approval`) tracks fixing it in the app first. If that lands
     first, this step keeps its precondition and expiry rather than adding them.
   - Gmail drafts stay unguarded, as now.
   - Deletes about 70 loop lines and about 80 queue lines.
   - Goes first: it is the smaller change, it is already on the Anthropic backend, and it gains the atomic claim
     and expiry.
   - **Needs Bryan:** it changes the path that decides whether a DM or calendar change happens (AUTONOMY.md:
     permissions).
3. **App B (chat assistant API):**
   - Both loops become `Agent.run` / `Agent.stream`, with `finalize` for its final-reply routing.
   - The skill loader becomes a `ToolRegistry`. Skills can stay as modules that register their tools.
   - The approval service keeps its encrypted store, push notification, link signing and content check behind
     `Approvals`.
   - Its tool calls start appearing in traces and `tool` events.
   - Deletes about 230 loop lines, about 60 loader lines and about 80 gate lines. Removing the unused older
     executor is a separate cleanup in that repo, and it can go first.
   - **Needs Bryan's approval:** merging deploys to production, and it changes the approval gate.

Each app step is one PR in that app's repo, filed there with app-specific detail. Each waits for the release in
step 1 and the pin-bump PR it triggers.

## Open questions for Bryan

1. **Where does reading tool calls live?** It could live in naip-llm (a `Result.tool_calls` list and a helper
   that builds tool-result messages) or inside the kit. **Recommended: inside naip-agent-kit for 0.1.0**, as
   private adapters for the two backends. One release instead of two, and naip-llm's API doesn't change. Move
   them into naip-llm if an app needs tool calls without the loop. The cost: `stream()` can't stream text from a
   step that may call tools, because naip-llm's OpenAI stream drops tool-call deltas (Goal 1). A reply the model
   writes after its last tool call arrives as one chunk unless the app uses `finalize` or `"final_call"`, as
   app B does today. Token streaming of every step would need `OpenAIBackend.stream` to accumulate
   `delta.tool_calls` and return a `response`, a naip-llm minor release before this one.
2. **Should the kit ship stores and notifiers?** That would mean a bucket store, a Neo4j store, Slack buttons and
   push links. **Recommended: no.** Ship the `ApprovalStore` protocol and `MemoryStore` only. Each app has one
   store and one transport, and they differ (app B encrypts payloads at rest). Shared code would serve one app
   each.
3. **A new `approval` event in the naip-obs event schema?** Fields: `action`, `status` (`requested`, `refused`,
   `approved`, `rejected`, `executed`, `failed`, `expired`), `seconds_to_decision`, and never the payload.
   **Recommended: yes.** A dashboard panel could then show how many approvals Bryan handles, how long they wait
   and how often he rejects, which is time he spends on approvals. It is an additive event, so existing
   dashboards and naip-control's `tools/outcomes.py` are unaffected.
4. **Name:** `naip-agent-kit` (import `naip.agent_kit`), as the component plan and this issue call it, or the
   shorter `naip-agent`? **Recommended: `naip-agent-kit`.** It matches the plan, and `naip.agent` would read as
   a framework.
5. **Default step cap and the max-steps behaviour?** App A uses 15 and stops; app B uses 6 and makes one last
   call without tools. **Recommended: a default of 10 with `"stop"`**, and each app sets its own value in its
   migration. Neither app's behaviour changes.
