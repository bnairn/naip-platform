from __future__ import annotations

import json
import logging

import pytest
from agent_kit_helpers import SENTINEL, SHAPES, offers_tools, tool_results

from naip.agent_kit import Agent, Done, ToolFinished, ToolRegistry, ToolStarted
from naip.agent_kit._wire import AnthropicWire, OpenAIWire, ToolCall, parse_arguments
from naip.agent_kit.testing import Call, FakeLLM, Reply
from naip.cost import BudgetExceeded
from naip.llm import ModelUnavailable

USER = [{"role": "user", "content": "hello"}]


def make_tools(log: list | None = None) -> ToolRegistry:
    log = log if log is not None else []
    tools = ToolRegistry()

    @tools.tool
    def lookup(query: str, limit: int = 3) -> str:
        """Look something up.

        Args:
            query: The search.
            limit: How many results.
        """
        log.append(("lookup", query, limit))
        return f"found {query}"

    @tools.tool
    def stats(name: str) -> dict:
        """Numbers for a name."""
        log.append(("stats", name))
        return {"name": name, "count": 2}

    @tools.tool
    def explode(reason: str) -> str:
        """Always fails."""
        log.append(("explode", reason))
        raise ValueError(f"secret detail {reason}")

    @tools.tool
    def big() -> str:
        """A large result."""
        return "x" * 500

    @tools.tool
    def whoami(*, ctx) -> str:
        """Who is asking."""
        return str(ctx["user"])

    return tools


@pytest.fixture(params=SHAPES)
def shape(request):
    return request.param


# ------------------------------------------------------------------------------------------ tool rounds

def test_two_tool_calls_run_in_order_and_return_together(shape):
    log: list = []
    llm = FakeLLM([Reply("Let me check.", [Call("lookup", {"query": "a"}, id="c1"), Call("stats", {"name": "b"},
                                                                                          id="c2")]),
                   Reply("All done.")], backend=shape)
    result = Agent(llm, make_tools(log)).run(USER)
    assert log == [("lookup", "a", 3), ("stats", "b")]
    assert (result.text, result.stop, result.steps) == ("All done.", "done", 2)
    assert [(c.name, c.ok) for c in result.calls] == [("lookup", True), ("stats", True)]
    assert result.calls[1].arguments == {"name": "b"} and result.calls[1].result == '{"name": "b", "count": 2}'
    assert tool_results(shape, result.messages) == [
        ("c1", "found a", False if shape == "anthropic" else None),
        ("c2", '{"name": "b", "count": 2}', False if shape == "anthropic" else None)]
    second = llm.requests[1]["messages"]
    if shape == "anthropic":
        assert second[-1]["role"] == "user" and len(second[-1]["content"]) == 2      # one message, both results
        assert [b.type for b in second[-2]["content"]] == ["text", "tool_use", "tool_use"]
    else:
        assert [m["role"] for m in second[-3:]] == ["assistant", "tool", "tool"]     # two consecutive tool messages
        assert [tc["id"] for tc in second[-3]["tool_calls"]] == ["c1", "c2"]
        assert json.loads(second[-3]["tool_calls"][0]["function"]["arguments"]) == {"query": "a"}
    assert result.messages[-1]["role"] == "assistant"
    assert USER == [{"role": "user", "content": "hello"}]     # the caller's list is not modified
    assert llm.requests[0]["method"] == "call" and offers_tools(llm.requests[0])


def test_every_call_passes_raise_on_truncation_false(shape, monkeypatch):
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("done")], backend=shape)
    seen = []
    original = llm.call

    def spy(*a, **kw):
        seen.append(kw.get("raise_on_truncation"))
        return original(*a, **kw)

    monkeypatch.setattr(llm, "call", spy)
    Agent(llm, make_tools(), max_tokens=500, effort="low").run(USER, system="sys", user="bryan")
    assert seen == [False, False]
    assert llm.requests[0]["system"] == "sys" and llm.requests[0]["extra"]["max_tokens"] == 500


@pytest.mark.parametrize("call, expected", [
    (Call("nope", {"q": SENTINEL}), "Unknown tool: nope."),
    (Call("lookup", "{not json " + SENTINEL), "Invalid arguments: not valid JSON."),
    (Call("lookup", f'["{SENTINEL}"]'), "Invalid arguments: expected a JSON object."),
    (Call("lookup", {"query": SENTINEL, "limit": SENTINEL}),
     "Invalid arguments: limit: Input should be a valid integer, unable to parse string as an integer."),
    (Call("lookup", {"limit": 2}), "Invalid arguments: query: Field required."),
    (Call("lookup", {"query": "a", SENTINEL: 1}), None),
])
def test_bad_calls_return_an_error_without_running_the_tool(shape, call, expected, caplog):
    # Anthropic sends `input` as an object; a string there is parsed the same way as OpenAI's arguments.
    log: list = []
    caplog.set_level(logging.DEBUG)
    llm = FakeLLM([Reply(calls=[call]), Reply("ok")], backend=shape)
    result = Agent(llm, make_tools(log)).run(USER)
    assert log == []
    [(_, content, is_error)] = tool_results(shape, result.messages)
    if expected is None:     # an extra key: names the key the model invented, which is not a value
        assert content.startswith("Invalid arguments: ") and "Extra inputs are not permitted" in content
    else:
        assert content == expected
        assert SENTINEL not in content
    assert is_error is (True if shape == "anthropic" else None)
    assert result.calls[0].ok is False and result.stop == "done"
    assert SENTINEL not in caplog.text


def test_a_tool_that_raises_gives_only_the_exception_type(shape, caplog):
    caplog.set_level(logging.DEBUG)
    llm = FakeLLM([Reply(calls=[Call("explode", {"reason": SENTINEL})]), Reply("sorry")], backend=shape)
    result = Agent(llm, make_tools()).run(USER)
    [(_, content, _)] = tool_results(shape, result.messages)
    assert content == "The tool failed (ValueError)."
    assert "explode" in caplog.text and "ValueError" in caplog.text
    assert SENTINEL not in caplog.text and "secret detail" not in caplog.text
    assert result.calls[0].ok is False


def test_results_are_cut_to_max_result_chars(shape):
    llm = FakeLLM([Reply(calls=[Call("big")]), Reply("ok")], backend=shape)
    result = Agent(llm, make_tools(), max_result_chars=100).run(USER)
    assert tool_results(shape, result.messages)[0][1] == "x" * 100


def test_ctx_reaches_a_tool_and_unavailable_tools_are_unknown(shape):
    tools = make_tools()

    @tools.tool(available=lambda ctx: ctx.get("google", False))
    def calendar() -> str:
        """Calendar."""
        return "busy"

    llm = FakeLLM([Reply(calls=[Call("whoami"), Call("calendar")]), Reply("ok")], backend=shape)
    result = Agent(llm, tools).run(USER, ctx={"user": "bryan"})
    assert [c for _, c, _ in tool_results(shape, result.messages)] == ["bryan", "Unknown tool: calendar."]
    names = [t["name"] if shape == "anthropic" else t["function"]["name"] for t in llm.requests[0]["tools"]]
    assert "calendar" not in names and "whoami" in names


def test_no_tools_registered_sends_no_tools(shape):
    llm = FakeLLM([Reply("hi")], backend=shape)
    result = Agent(llm, ToolRegistry()).run(USER)
    assert result.text == "hi" and llm.requests[0]["tools"] is None


# ------------------------------------------------------------------------------------------ stops

def test_pause_turn_is_sent_back_unchanged_and_counts_as_a_step():
    llm = FakeLLM([Reply("searching", stop_reason="pause_turn"), Reply("found it")], backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert (result.text, result.stop, result.steps) == ("found it", "done", 2)
    first_content = llm.requests[1]["messages"][-1]["content"]
    assert llm.requests[1]["messages"][-1]["role"] == "assistant"
    assert [b.text for b in first_content] == ["searching"]
    assert result.messages[1]["content"] is first_content       # the same objects, not a copy


def test_pause_turn_hitting_max_steps_stops():
    llm = FakeLLM([Reply("a", stop_reason="pause_turn")], backend="anthropic")
    result = Agent(llm, make_tools(), max_steps=1).run(USER)
    assert (result.text, result.stop, result.steps) == ("a", "max_steps", 1)


def test_refusal_ends_the_run(shape):
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]),
                   Reply(stop_reason="refusal" if shape == "anthropic" else "content_filter")], backend=shape)
    result = Agent(llm, make_tools()).run(USER)
    assert (result.text, result.stop, result.steps) == ("", "refused", 2)


def test_truncation_ends_the_run_and_runs_no_tool_from_that_response(shape):
    log: list = []
    reason = "max_tokens" if shape == "anthropic" else "length"
    llm = FakeLLM([Reply("partial answer", [Call("lookup", {"query": "a"})], stop_reason=reason)], backend=shape)
    result = Agent(llm, make_tools(log)).run(USER)
    assert (result.text, result.stop, result.steps) == ("partial answer", "truncated", 1)
    assert log == [] and result.calls == []


def test_max_steps_stop_returns_the_last_text(shape):
    llm = FakeLLM([Reply("step one", [Call("lookup", {"query": "a"})]),
                   Reply("step two", [Call("lookup", {"query": "b"})])], backend=shape)
    result = Agent(llm, make_tools(), max_steps=2).run(USER)
    assert (result.text, result.stop, result.steps) == ("step two", "max_steps", 2)
    assert len(llm.requests) == 2 and len(result.calls) == 2


def test_max_steps_final_call_makes_exactly_one_call_without_tools(shape):
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("summary"), Reply("never used")],
                  backend=shape)
    result = Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call").run(USER)
    assert (result.text, result.stop, result.steps) == ("summary", "max_steps", 2)
    assert len(llm.requests) == 2 and llm.remaining == 1
    assert not offers_tools(llm.requests[1])
    if shape == "anthropic":   # tool blocks in the history: the tools stay declared, tool_choice none
        assert llm.requests[1]["tool_choice"] == {"type": "none"} and llm.requests[1]["tools"]
    else:
        assert llm.requests[1]["tools"] is None
    assert result.messages[-1] == {"role": "assistant", "content": "summary"}


def test_final_call_can_be_refused_or_truncated(shape):
    trunc = "max_tokens" if shape == "anthropic" else "length"
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("cut", stop_reason=trunc)], backend=shape)
    assert Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call").run(USER).stop == "truncated"
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply(stop_reason="refusal")], backend=shape)
    assert Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call").run(USER).stop == "refused"


def test_fallback_without_tools_after_model_unavailable(shape):
    llm = FakeLLM([ModelUnavailable("down"), Reply("plain answer")], backend=shape)
    result = Agent(llm, make_tools(), fallback_without_tools=True).run(USER)
    assert (result.text, result.stop, result.steps) == ("plain answer", "done", 2)
    assert offers_tools(llm.requests[0]) and not offers_tools(llm.requests[1])


@pytest.mark.parametrize("exc, fallback", [
    (BudgetExceeded(5.0, 5.0, "daily"), True), (RuntimeError("other"), True),
    (BudgetExceeded(5.0, 5.0, "daily"), False), (RuntimeError("other"), False), (ModelUnavailable("down"), False)])
def test_other_errors_propagate(shape, exc, fallback):
    llm = FakeLLM([exc, Reply("unused")], backend=shape)
    with pytest.raises(type(exc)):
        Agent(llm, make_tools(), fallback_without_tools=fallback).run(USER)
    assert len(llm.requests) == 1


def test_finalize_gets_the_messages_after_the_last_tool_round(shape):
    seen = []

    def finalize(messages):
        seen.append(list(messages))
        return "final from another route"

    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("model's own text")], backend=shape)
    result = Agent(llm, make_tools(), finalize=finalize).run(USER)
    assert (result.text, result.stop, result.steps) == ("final from another route", "done", 2)
    [msgs] = seen
    assert msgs == llm.requests[1]["messages"]      # what the last model call saw: ends with the tool results
    assert result.messages[-1] == {"role": "assistant", "content": "final from another route"}


def test_finalize_sees_reply_gets_the_models_last_reply_on_done(shape):
    seen = []

    def finalize(messages):
        seen.append(list(messages))
        return "report"

    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("the model's answer")], backend=shape)
    agent = Agent(llm, make_tools(), finalize=finalize, finalize_sees_reply=True)
    result = agent.run(USER)
    [msgs] = seen
    assert msgs[:-1] == llm.requests[1]["messages"]
    assert msgs[-1]["role"] == "assistant"
    if shape == "anthropic":
        assert [b.text for b in msgs[-1]["content"] if b.type == "text"] == ["the model's answer"]
    else:
        assert msgs[-1]["content"] == "the model's answer"
    assert (result.text, result.stop) == ("report", "done")
    assert result.messages[-2:] == [llm.requests[1]["messages"][-1], {"role": "assistant", "content": "report"}]
    # stream() hands finalize the same messages, and yields only the finalize text
    seen.clear()
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("the model's answer")], backend=shape)
    events = list(Agent(llm, make_tools(), finalize=finalize, finalize_sees_reply=True).stream(USER))
    assert [e for e in events if isinstance(e, str)] == ["report"]
    assert seen[0][-1]["role"] == "assistant"


def test_finalize_sees_reply_at_max_steps_gets_the_tool_results(shape):
    seen = []

    def finalize(messages):
        seen.append(list(messages))
        return "report"

    llm = FakeLLM([Reply("checking", [Call("lookup", {"query": "a"})])], backend=shape)
    result = Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call", finalize=finalize,
                   finalize_sees_reply=True).run(USER)
    assert (result.text, result.stop) == ("report", "max_steps")
    [msgs] = seen
    assert [c for _, c, _ in tool_results(shape, msgs)] == ["found a"]
    assert msgs[-1]["role"] == ("user" if shape == "anthropic" else "tool")   # no reply after the tool round


def test_finalize_iterator_streams_and_replaces_final_call(shape):
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})])], backend=shape)
    agent = Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call",
                  finalize=lambda m: iter(["a ", "b ", "c"]))
    events = list(agent.stream(USER))
    assert [e for e in events if isinstance(e, str)] == ["a ", "b ", "c"]
    assert events[-1].result.text == "a b c" and events[-1].result.stop == "max_steps"


def test_bad_configuration_raises():
    llm = FakeLLM([])
    with pytest.raises(ValueError):
        Agent(llm, make_tools(), max_steps=0)
    with pytest.raises(ValueError):
        Agent(llm, make_tools(), on_max_steps="retry")
    with pytest.raises(ValueError, match="tool_choice"):
        Agent(llm, make_tools(), tool_choice={"type": "auto"})
    with pytest.raises(ValueError, match="finalize_sees_reply"):
        Agent(llm, make_tools(), finalize_sees_reply=True)


# ------------------------------------------------------------------------------------------ streaming

def script(shape):
    return [Reply(calls=[Call("lookup", {"query": "a"}, id="c1"), Call("explode", {"reason": "r"}, id="c2")]),
            Reply("The answer is here.")]


def test_stream_yields_tool_events_then_text_then_done_and_matches_run(shape):
    events = list(Agent(FakeLLM(script(shape), backend=shape), make_tools()).stream(USER))
    assert events[:4] == [ToolStarted("lookup"), ToolFinished("lookup", True, None),
                          ToolStarted("explode"), ToolFinished("explode", False, None)]
    assert events[4:-1] == ["The answer is here."]      # the model ended on its own: one chunk
    assert isinstance(events[-1], Done)
    run_result = Agent(FakeLLM(script(shape), backend=shape), make_tools()).run(USER)
    assert events[-1].result == run_result


def test_stream_openai_tool_round_goes_through_call_and_final_call_streams():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("the final reply in words")],
                  backend="openai")
    events = list(Agent(llm, make_tools(), max_steps=1, on_max_steps="final_call").stream(USER))
    assert [r["method"] for r in llm.requests] == ["call", "stream"]
    assert not any(offers_tools(r) for r in llm.requests if r["method"] == "stream")
    deltas = [e for e in events if isinstance(e, str)]
    assert len(deltas) > 1 and "".join(deltas) == "the final reply in words"
    assert events[0] == ToolStarted("lookup") and events[-1].result.text == "the final reply in words"


def test_stream_fallback_streams_and_handles_refusal_and_truncation(shape):
    llm = FakeLLM([ModelUnavailable("down"), Reply("two words")], backend=shape)
    events = list(Agent(llm, make_tools(), fallback_without_tools=True).stream(USER))
    assert [e for e in events if isinstance(e, str)] == ["two ", "words"]
    assert llm.requests[1]["method"] == "stream"
    trunc = "max_tokens" if shape == "anthropic" else "length"
    llm = FakeLLM([ModelUnavailable("down"), Reply("cut off", stop_reason=trunc)], backend=shape)
    assert list(Agent(llm, make_tools(), fallback_without_tools=True).stream(USER))[-1].result.stop == "truncated"
    llm = FakeLLM([ModelUnavailable("down"), Reply(stop_reason="refusal")], backend=shape)
    assert list(Agent(llm, make_tools(), fallback_without_tools=True).stream(USER))[-1].result.stop == "refused"


def test_wire_adapters_read_dict_shaped_responses():
    assert parse_arguments("") == ({}, None) and parse_arguments(None) == ({}, None)
    a = {"content": [{"type": "text", "text": "hi"}, {"type": "tool_use", "id": "t1", "name": "x", "input": {"a": 1}}]}
    assert AnthropicWire.tool_calls(a) == [ToolCall("t1", "x", {"a": 1})]
    o = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "x", "arguments": '{"a": 1}'}}]}}]}
    assert OpenAIWire.tool_calls(o) == [ToolCall("c1", "x", '{"a": 1}')]
    assert OpenAIWire.assistant_message(o) == {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "x", "arguments": '{"a": 1}'}}]}
    assert OpenAIWire.tool_calls({"choices": []}) == [] and AnthropicWire.result_messages([]) == []


def test_fake_llm_script_exhausted_is_an_assertion():
    with pytest.raises(AssertionError, match="exhausted"):
        Agent(FakeLLM([]), make_tools()).run(USER)
