"""Agent: one model-driven tool loop over a naip-llm LLM, on the Anthropic or an OpenAI-compatible backend.

    agent = Agent(LLM.from_env(), tools, approvals=approvals, purpose="chat", max_steps=15)
    result = agent.run(messages, system=system)            # AgentResult(text, stop, steps, calls, messages, ...)
    for event in agent.stream(messages):    # ServerToolFinished | ToolStarted | ToolFinished | str | Done
        ...

Every step that offers tools goes through `llm.call` (naip-llm's OpenAI stream drops tool calls), in `run()`
and `stream()` alike. Text is streamed through `llm.stream` only from `finalize` or a final call made without
tools (`on_max_steps="final_call"`, `fallback_without_tools`); otherwise the reply is yielded as one chunk.

Failures inside a step never reach the model as exception text: an unknown tool, bad arguments or a tool that
raises become an error result naming the field or the exception type. A refusal or truncation ends the run with
stop="refused" / "truncated". `naip.llm.ModelUnavailable` propagates unless `fallback_without_tools=True`;
`BudgetExceeded` and anything else always propagate.

Anthropic code execution: once a response names a `container`, every later call in the run (including a final
call) passes `container=<its id>`, so the steps share one sandbox; `AgentResult.container_id` reports it. Each
server tool result block in a response (`*_tool_result`) becomes a `ServerToolFinished` event, before that step's
other events, with the block's type and whether it is an error object, never its content.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from naip import obs
from naip.agent_kit._wire import AnthropicWire, OpenAIWire, ToolCall, ToolResult, parse_arguments
from naip.agent_kit.approvals import Approvals
from naip.agent_kit.tools import ToolRegistry, validation_message
from naip.llm import ModelUnavailable, Refused

_log = logging.getLogger("naip.agent_kit")

UNKNOWN_TOOL_SPAN = "unknown_tool"   # span and `tool` event name for a call to a tool the run didn't offer

Stop = Literal["done", "max_steps", "refused", "truncated"]


@dataclass
class CallRecord:
    name: str
    ok: bool
    seconds: float = field(compare=False)
    approval_id: str | None = None          # set when the call was queued instead of run
    arguments: dict | None = field(default=None, repr=False)   # in memory only; never logged or traced by default
    result: str | None = field(default=None, repr=False)


@dataclass
class AgentResult:
    text: str
    stop: Stop
    steps: int                  # model calls made
    calls: list[CallRecord]
    messages: list              # the conversation including tool turns, in the backend's format
    container_id: str | None = None   # the code-execution container the run used (Anthropic only)


@dataclass(frozen=True)
class ToolStarted:
    name: str


@dataclass(frozen=True)
class ToolFinished:
    name: str
    ok: bool
    approval_id: str | None = None


@dataclass(frozen=True)
class ServerToolFinished:
    """A server tool (code execution, web search, web fetch, ...) returned a result block in a response. `ok` is
    false when the block's content is an error object. The block's content never goes on the event."""
    name: str           # e.g. "bash_code_execution", "web_search"
    block_type: str     # e.g. "bash_code_execution_tool_result"
    ok: bool


@dataclass(frozen=True)
class Done:
    result: AgentResult


Event = ToolStarted | ToolFinished | ServerToolFinished | str | Done


@dataclass
class _Run:
    container_id: str | None = None


class ToolCallFailed(Exception):
    """Raised inside a tool span so the span and the `tool` event are marked as errors. Carries only a kind
    (an exception type or "InvalidArguments"), never the exception text or the arguments."""


@dataclass
class _Outcome:
    ok: bool
    text: str
    is_error: bool = False
    kind: str | None = None             # why it failed, for the span
    approval_id: str | None = None
    arguments: dict | None = None


def _encode(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


class Agent:
    def __init__(self, llm: Any, tools: ToolRegistry, *, approvals: Approvals | None = None,
                 purpose: str = "agent", max_steps: int = 10, on_max_steps: Literal["final_call", "stop"] = "stop",
                 fallback_without_tools: bool = False, max_result_chars: int = 60_000,
                 finalize: Callable[[list], str | Iterator[str]] | None = None, finalize_sees_reply: bool = False,
                 **call_kwargs: Any) -> None:
        """`finalize(messages)` writes the reply instead of the model, after a reply with no tool calls
        (stop="done") or at `max_steps` with `on_max_steps="final_call"`. By default its messages end where the
        last model call's did (the tool results), so it can call a model on them. With
        `finalize_sees_reply=True`, on stop="done" they also end with the reply the model just wrote, for a
        hook that summarises the run. At `max_steps` there is no such reply. `AgentResult.messages` ends with
        the finalize text either way."""
        if max_steps < 1:
            raise ValueError("max_steps must be at least 1")
        if on_max_steps not in ("final_call", "stop"):
            raise ValueError("on_max_steps must be 'final_call' or 'stop'")
        if finalize_sees_reply and finalize is None:
            raise ValueError("finalize_sees_reply needs a finalize hook")
        clash = {"tool_choice", "raise_on_truncation", "stream", "system", "user", "messages"} & set(call_kwargs)
        if clash:
            raise ValueError(f"the agent sets {sorted(clash)} itself")
        backend = getattr(getattr(llm, "backend", None), "name", None)
        self.wire: Any = AnthropicWire if backend == "anthropic" else OpenAIWire
        if self.wire is OpenAIWire and tools.has_provider_tools:
            raise ValueError(f"provider tools work only on the Anthropic backend, and this LLM's is {backend!r}")
        self.llm, self.tools, self.approvals, self.purpose = llm, tools, approvals, purpose
        self.max_steps, self.on_max_steps = max_steps, on_max_steps
        self.fallback_without_tools, self.max_result_chars = fallback_without_tools, max_result_chars
        self.finalize, self.finalize_sees_reply, self.call_kwargs = finalize, finalize_sees_reply, call_kwargs

    # ----------------------------------------------------------------------------------------- public
    def run(self, messages: list, *, system: Any = None, ctx: Any = None, user: str | None = None) -> AgentResult:
        result: AgentResult | None = None
        for event in self._loop(messages, system, ctx, user, streaming=False):
            if isinstance(event, Done):
                result = event.result
        assert result is not None
        return result

    def stream(self, messages: list, *, system: Any = None, ctx: Any = None,
               user: str | None = None) -> Iterator[Event]:
        """Yields ServerToolFinished for each server tool result in a response, ToolStarted / ToolFinished for
        each client tool call, then text deltas, then Done(result)."""
        yield from self._loop(messages, system, ctx, user, streaming=True)

    # ----------------------------------------------------------------------------------------- loop
    def _loop(self, messages: list, system: Any, ctx: Any, user: str | None, streaming: bool) -> Iterator[Event]:
        result: AgentResult | None = None
        run = _Run(self._initial_container())
        with obs.step("agent", purpose=self.purpose) as span:
            result = yield from self._steps(run, list(messages), system, ctx, user, streaming)
            result.container_id = run.container_id
            span.set(steps=result.steps, tool_calls=len(result.calls), stop=result.stop)
        yield Done(result)

    # ----------------------------------------------------------------------------------------- container
    def _initial_container(self) -> str | None:
        """The container id the caller passed in `container=` (a string, or an object with an `id`), if any."""
        if self.wire is not AnthropicWire:
            return None
        given = self.call_kwargs.get("container")
        cid = given.get("id") if isinstance(given, dict) else given
        return cid if isinstance(cid, str) and cid else None

    def _kwargs(self, run: _Run) -> dict:
        """call_kwargs, with `container` set to the run's container once a response has named one. A caller's
        container object (e.g. one listing skills) keeps its other fields."""
        if run.container_id is None:
            return self.call_kwargs
        given = self.call_kwargs.get("container")
        container = {**given, "id": run.container_id} if isinstance(given, dict) else run.container_id
        return {**self.call_kwargs, "container": container}

    def _note_container(self, run: _Run, response: Any) -> None:
        cid = self.wire.container_id(response)
        if cid:
            run.container_id = cid

    def _steps(self, run: _Run, msgs: list, system: Any, ctx: Any, user: str | None,
               streaming: bool) -> Iterator[Any]:
        available = self.tools.available(ctx)          # each tool's available(ctx) is called once per run
        specs = self.tools._specs(self.wire.name, available)
        offered = {t.name for t in available}
        offer = {"tools": specs} if specs else {}
        calls: list[CallRecord] = []
        steps, last_text = 0, ""
        while steps < self.max_steps:
            steps += 1
            try:
                r = self._call(run, msgs, system, user, offer)
            except Refused:
                return AgentResult("", "refused", steps, calls, msgs)
            except ModelUnavailable:
                if not self.fallback_without_tools:
                    raise
                return (yield from self._final(run, msgs, system, user, specs, steps + 1, calls, "done", streaming))
            self._note_container(run, r.response)
            for s in self.wire.server_results(r.response):
                yield ServerToolFinished(s.name, s.block_type, s.ok)
            last_text = r.text or ""
            if r.stop_reason in self.wire.truncated:
                # Tool calls in a cut-off response may be incomplete: none of them run.
                if last_text:
                    yield last_text
                return AgentResult(last_text, "truncated", steps, calls, msgs)
            if self.wire.is_pause(r.stop_reason):
                msgs.append(self.wire.assistant_message(r.response))
                continue
            tool_calls = self.wire.tool_calls(r.response)
            if not tool_calls:
                if self.finalize is not None:
                    reply = [self.wire.assistant_message(r.response)] if self.finalize_sees_reply else []
                    return (yield from self._finalize(msgs, steps, calls, "done", reply))
                msgs.append(self.wire.assistant_message(r.response))
                if last_text:
                    yield last_text
                return AgentResult(last_text, "done", steps, calls, msgs)
            msgs.append(self.wire.assistant_message(r.response))
            results = []
            for tc in tool_calls:
                yield ToolStarted(tc.name)
                record, outcome = self._run_tool(tc, offered, ctx, user)
                calls.append(record)
                results.append(ToolResult(tc, outcome.text, outcome.is_error))
                yield ToolFinished(record.name, record.ok, record.approval_id)
            msgs.extend(self.wire.result_messages(results))
        if self.on_max_steps == "final_call":
            if self.finalize is not None:
                return (yield from self._finalize(msgs, steps, calls, "max_steps"))
            return (yield from self._final(run, msgs, system, user, specs, steps + 1, calls, "max_steps", streaming))
        if last_text:
            yield last_text
        return AgentResult(last_text, "max_steps", steps, calls, msgs)

    def _call(self, run: _Run, msgs: list, system: Any, user: str | None, tools_kw: dict) -> Any:
        return self.llm.call(self.purpose, msgs, system=system, user=user, raise_on_truncation=False,
                             **tools_kw, **self._kwargs(run))

    def _final(self, run: _Run, msgs: list, system: Any, user: str | None, specs: list[dict], steps: int,
               calls: list[CallRecord], stop: Stop, streaming: bool) -> Iterator[Any]:
        """One call that can't use tools: streamed through llm.stream in stream(), llm.call in run()."""
        kw = {"system": system, "user": user, "raise_on_truncation": False, **self.wire.without_tools(specs),
              **self._kwargs(run)}
        try:
            if streaming:
                s = self.llm.stream(self.purpose, msgs, **kw)
                parts = []
                for delta in s:
                    parts.append(delta)
                    yield delta
                text, stop_reason = "".join(parts), (s.result.stop_reason if s.result else None)
                if s.result is not None:
                    self._note_container(run, s.result.response)
            else:
                r = self.llm.call(self.purpose, msgs, **kw)
                text, stop_reason = r.text or "", r.stop_reason
                self._note_container(run, r.response)
                if text:
                    yield text
        except Refused:
            return AgentResult("", "refused", steps, calls, msgs)
        if stop_reason in self.wire.truncated:
            return AgentResult(text, "truncated", steps, calls, msgs)
        msgs.append({"role": "assistant", "content": text})
        return AgentResult(text, stop, steps, calls, msgs)

    def _finalize(self, msgs: list, steps: int, calls: list[CallRecord], stop: Stop,
                  reply: list | None = None) -> Iterator[Any]:
        out = self.finalize(list(msgs) + (reply or []))  # type: ignore[misc]
        if isinstance(out, str):
            text = out
            if text:
                yield text
        else:
            parts = []
            for delta in out:
                parts.append(delta)
                yield delta
            text = "".join(parts)
        msgs.append({"role": "assistant", "content": text})
        return AgentResult(text, stop, steps, calls, msgs)

    # ----------------------------------------------------------------------------------------- tools
    def _run_tool(self, tc: ToolCall, offered: set[str], ctx: Any, user: str | None) -> tuple[CallRecord, _Outcome]:
        t0 = time.monotonic()
        outcome = _Outcome(False, "The tool failed.", True, "Unknown")
        # A name the run didn't offer is model output, so the span and the `tool` event get a fixed name.
        # The model's error result and CallRecord keep the real one: they stay in the conversation and the app.
        span_name = tc.name if tc.name in offered else UNKNOWN_TOOL_SPAN
        try:
            with obs.tool(span_name, agent=self.purpose) as span:
                outcome = self._execute(tc, offered, ctx, user, span)
                if outcome.approval_id:
                    span.set(approval="pending")
                span.output(outcome.text)
                if not outcome.ok:
                    raise ToolCallFailed(outcome.kind or "Error")
        except ToolCallFailed:
            pass
        record = CallRecord(tc.name, outcome.ok, round(time.monotonic() - t0, 6), outcome.approval_id,
                            outcome.arguments, outcome.text)
        return record, outcome

    def _execute(self, tc: ToolCall, offered: set[str], ctx: Any, user: str | None, span: Any) -> _Outcome:
        if tc.name not in offered:
            return _Outcome(False, f"Unknown tool: {tc.name}.", True, "UnknownTool")
        args, problem = parse_arguments(tc.arguments)
        if args is None:
            return _Outcome(False, problem or "Invalid arguments.", True, "InvalidArguments")
        span.input(args)
        try:
            kwargs = self.tools.validate(tc.name, args)
        except ValidationError as e:
            return _Outcome(False, validation_message(e), True, "InvalidArguments", arguments=args)
        tool = self.tools.get(tc.name)
        assert tool is not None
        if tool.action is not None and (self.approvals is None or self.approvals.needs_approval(tool.action)):
            return self._queue(tool, args, user)
        try:
            value = self.tools.invoke(tc.name, kwargs, ctx)
        except Exception as e:  # noqa: BLE001 - the model and the log get the exception type only
            kind = type(e).__name__
            _log.warning("tool %s failed (%s)", tc.name, kind)
            return _Outcome(False, f"The tool failed ({kind}).", True, kind, arguments=args)
        return _Outcome(True, _encode(value)[: self.max_result_chars], arguments=args)

    def _queue(self, tool: Any, args: dict, user: str | None) -> _Outcome:
        """A guarded tool never runs in the loop: it becomes an approval request, or an error with no gate."""
        if self.approvals is None:
            return _Outcome(False, "This action needs approval and no approval gate is configured, so it was not "
                            "run.", True, "NoApprovalGate", arguments=args)
        try:
            description = tool.describe(args) if tool.describe else f"{tool.action}: {tool.name}"
            res = self.approvals.request(tool.action, args, tool=tool.name, description=description, user=user)
        except Exception as e:  # noqa: BLE001
            kind = type(e).__name__
            _log.warning("approval request for %s failed (%s)", tool.name, kind)
            return _Outcome(False, f"The tool failed ({kind}).", True, kind, arguments=args)
        if res.get("status") == "pending_approval":
            text = json.dumps({"status": "pending_approval", "approval_id": res["approval_id"],
                               "message": "Queued for approval. Nothing happens until it is approved."})
            return _Outcome(True, text, approval_id=res["approval_id"], arguments=args)
        text = json.dumps({"status": "refused", "reason": res.get("reason")}, ensure_ascii=False)
        return _Outcome(False, text, False, "ApprovalRefused", arguments=args)
