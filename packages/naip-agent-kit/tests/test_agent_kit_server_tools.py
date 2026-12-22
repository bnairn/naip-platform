"""Code execution: the run keeps one container across its calls, and server tool results show up in stream()."""

from __future__ import annotations

import logging

import pytest
from agent_kit_helpers import SENTINEL

from naip.agent_kit import Agent, Done, ServerToolFinished, ToolFinished, ToolRegistry, ToolStarted
from naip.agent_kit._wire import AnthropicWire, OpenAIWire, ServerResult
from naip.agent_kit.testing import Call, FakeLLM, Reply, ServerCall

USER = [{"role": "user", "content": "analyse the file"}]
BASH = ServerCall("bash_code_execution", "bash_code_execution_tool_result")
EDIT = ServerCall("text_editor_code_execution", "text_editor_code_execution_tool_result")


def make_tools() -> ToolRegistry:
    tools = ToolRegistry()

    @tools.tool
    def lookup(query: str) -> str:
        """Look something up."""
        return f"found {query}"

    return tools


def container_sent(request: dict):
    return request["extra"].get("container")


# ------------------------------------------------------------------------------------------ container reuse

@pytest.mark.parametrize("streaming", [False, True])
def test_the_first_responses_container_is_sent_on_every_later_call_including_the_final_call(streaming):
    llm = FakeLLM([Reply("step 1", [Call("lookup", {"query": "a"})], server=[BASH], container="c1"),
                   Reply("step 2", [Call("lookup", {"query": "b"})], server=[EDIT]),
                   Reply("step 3", [Call("lookup", {"query": "c"})], container="c1"),
                   Reply("the summary")], backend="anthropic")
    agent = Agent(llm, make_tools(), max_steps=3, on_max_steps="final_call", max_tokens=500)
    if streaming:
        result = list(agent.stream(USER))[-1].result
    else:
        result = agent.run(USER)
    assert (result.text, result.stop, result.steps) == ("the summary", "max_steps", 4)
    assert [container_sent(r) for r in llm.requests] == [None, "c1", "c1", "c1"]
    assert llm.requests[-1]["method"] == ("stream" if streaming else "call")
    assert all(r["extra"]["max_tokens"] == 500 for r in llm.requests)
    assert result.container_id == "c1"


def test_a_run_without_code_execution_sends_no_container():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("done")], backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert [container_sent(r) for r in llm.requests] == [None, None]
    assert result.container_id is None


def test_a_container_passed_by_the_caller_is_kept_and_reported():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("done")], backend="anthropic")
    result = Agent(llm, make_tools(), container="c0").run(USER)       # no clash error
    assert [container_sent(r) for r in llm.requests] == ["c0", "c0"]
    assert result.container_id == "c0"


def test_a_container_object_keeps_its_other_fields_and_gains_the_id():
    skills = [{"type": "anthropic", "skill_id": "xlsx", "version": "latest"}]
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})], container="c9"), Reply("done")],
                  backend="anthropic")
    result = Agent(llm, make_tools(), container={"skills": skills}).run(USER)
    assert container_sent(llm.requests[0]) == {"skills": skills}
    assert container_sent(llm.requests[1]) == {"skills": skills, "id": "c9"}
    assert result.container_id == "c9"


def test_a_new_container_in_a_later_response_replaces_the_old_one():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})], container="c1"),
                   Reply(calls=[Call("lookup", {"query": "b"})], container="c2"), Reply("done")],
                  backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert [container_sent(r) for r in llm.requests] == [None, "c1", "c2"]
    assert result.container_id == "c2"


def test_each_run_starts_without_the_previous_runs_container():
    llm = FakeLLM([Reply("one", container="c1"), Reply("two")], backend="anthropic")
    agent = Agent(llm, make_tools())
    assert agent.run(USER).container_id == "c1"
    second = agent.run(USER)
    assert container_sent(llm.requests[1]) is None and second.container_id is None


def test_a_pause_turn_carries_the_container_forward():
    llm = FakeLLM([Reply("working", server=[BASH], stop_reason="pause_turn", container="c1"), Reply("done")],
                  backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert container_sent(llm.requests[1]) == "c1" and result.container_id == "c1"


def test_refused_and_truncated_runs_still_report_the_container():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})], container="c1"), Reply(stop_reason="refusal")],
                  backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert (result.stop, result.container_id) == ("refused", "c1")
    llm = FakeLLM([Reply("cut", stop_reason="max_tokens", container="c1")], backend="anthropic")
    result = Agent(llm, make_tools()).run(USER)
    assert (result.stop, result.container_id) == ("truncated", "c1")


def test_the_openai_wire_is_unchanged_by_a_container_kwarg():
    llm = FakeLLM([Reply(calls=[Call("lookup", {"query": "a"})]), Reply("done")], backend="openai")
    events = list(Agent(llm, make_tools(), container="c0").stream(USER))
    assert [container_sent(r) for r in llm.requests] == ["c0", "c0"]      # passed through as given, as before
    assert events[-1].result.container_id is None
    assert not any(isinstance(e, ServerToolFinished) for e in events)


def test_fake_llm_refuses_server_blocks_on_the_openai_shape():
    with pytest.raises(ValueError, match="Anthropic"):
        FakeLLM([Reply("x", container="c1")], backend="openai")
    with pytest.raises(ValueError, match="Anthropic"):
        FakeLLM([Reply("x", server=[BASH])], backend="openrouter")


# ------------------------------------------------------------------------------------------ server tool events

def test_stream_reports_each_server_tool_result_in_order_before_the_steps_other_events(caplog):
    caplog.set_level(logging.DEBUG)
    search = ServerCall("web_search", "web_search_tool_result", input={"query": SENTINEL},
                        content=[{"type": "web_search_result", "title": SENTINEL}])
    fetch_error = ServerCall("web_fetch", "web_fetch_tool_result", ok=False)
    llm = FakeLLM([Reply("checking", [Call("lookup", {"query": "a"})], server=[BASH, EDIT], container="c1"),
                   Reply("found it", server=[search, fetch_error]),
                   ], backend="anthropic")
    events = list(Agent(llm, make_tools()).stream(USER))
    assert events[:-1] == [
        ServerToolFinished("bash_code_execution", "bash_code_execution_tool_result", True),
        ServerToolFinished("text_editor_code_execution", "text_editor_code_execution_tool_result", True),
        ToolStarted("lookup"), ToolFinished("lookup", True, None),
        ServerToolFinished("web_search", "web_search_tool_result", True),
        ServerToolFinished("web_fetch", "web_fetch_tool_result", False),
        "found it"]
    assert isinstance(events[-1], Done) and SENTINEL not in caplog.text
    assert all(SENTINEL not in repr(e) for e in events[:-1])
    # the blocks themselves stay in the conversation, unchanged
    assert [b.type for b in events[-1].result.messages[1]["content"]] == [
        "text", "server_tool_use", "bash_code_execution_tool_result", "server_tool_use",
        "text_editor_code_execution_tool_result", "tool_use"]


def test_a_step_with_only_server_tools_still_produces_events():
    llm = FakeLLM([Reply(server=[BASH], stop_reason="pause_turn"), Reply("done", server=[BASH])],
                  backend="anthropic")
    events = list(Agent(llm, make_tools()).stream(USER))
    assert [e for e in events if isinstance(e, ServerToolFinished)] == [
        ServerToolFinished("bash_code_execution", "bash_code_execution_tool_result", True)] * 2


def test_run_matches_stream_with_server_tools():
    def script():
        return [Reply("a", [Call("lookup", {"query": "a"})], server=[BASH], container="c1"), Reply("b")]
    streamed = list(Agent(FakeLLM(script()), make_tools()).stream(USER))[-1].result
    assert streamed == Agent(FakeLLM(script()), make_tools()).run(USER)


@pytest.mark.parametrize("content, ok", [
    ({"type": "bash_code_execution_result", "stdout": "", "stderr": "boom", "return_code": 1}, True),
    ({"type": "bash_code_execution_tool_result_error", "error_code": "unavailable"}, False),
    ({"type": "web_fetch_tool_error", "error_code": "url_not_accessible"}, False),
    ({"error_code": "max_uses_exceeded"}, False),
    ([{"type": "web_search_result"}], True),
    ("plain text", True),
    (None, True),
])
def test_server_results_read_dict_blocks_and_tell_errors_from_results(content, ok):
    response = {"content": [{"type": "server_tool_use", "id": "s1", "name": "web_fetch", "input": {}},
                            {"type": "web_fetch_tool_result", "tool_use_id": "s1", "content": content},
                            {"type": "tool_result", "tool_use_id": "x"},
                            {"type": "mcp_tool_result", "tool_use_id": "unknown", "is_error": True}],
                "container": {"id": "c7"}}
    assert AnthropicWire.server_results(response) == [ServerResult("web_fetch", "web_fetch_tool_result", ok),
                                                      ServerResult("mcp", "mcp_tool_result", False)]
    assert AnthropicWire.container_id(response) == "c7"
    assert AnthropicWire.container_id({"container": None}) is None
    assert OpenAIWire.server_results(response) == [] and OpenAIWire.container_id(response) is None
