from __future__ import annotations

import ast
from pathlib import Path
from typing import Literal

import pytest

from naip.agent_kit import Agent, Pending, Tool, ToolRegistry
from naip.agent_kit.testing import FakeLLM
from naip.agent_kit.tools import parse_docstring, schema_for


def plan_trip(city: str, nights: int, budget: float, refundable: bool, tags: list[str],
              cabin: Literal["economy", "business"], note: str | None = None, party: int = 2, *, ctx) -> str:
    """Plan a trip.

    Looks up options and returns a summary.

    Args:
        city: Where to go.
        nights: How many nights,
            counted from check-in.
        budget: Total budget in USD.
        refundable: Only refundable fares.
        tags: Labels to attach.
        cabin: Cabin class.
        note: Optional note for the agent.
        party (int): Number of travellers.

    Returns:
        A summary.
    """
    return "ok"


def test_schema_from_hints_and_docstring_snapshot():
    description, schema = schema_for(plan_trip)
    assert description == "Plan a trip.\n\nLooks up options and returns a summary."
    assert schema == {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "city": {"type": "string", "description": "Where to go."},
            "nights": {"type": "integer", "description": "How many nights, counted from check-in."},
            "budget": {"type": "number", "description": "Total budget in USD."},
            "refundable": {"type": "boolean", "description": "Only refundable fares."},
            "tags": {"type": "array", "items": {"type": "string"}, "description": "Labels to attach."},
            "cabin": {"type": "string", "enum": ["economy", "business"], "description": "Cabin class."},
            "note": {"anyOf": [{"type": "string"}, {"type": "null"}], "default": None,
                     "description": "Optional note for the agent."},
            "party": {"type": "integer", "default": 2, "description": "Number of travellers."},
        },
        "required": ["city", "nights", "budget", "refundable", "tags", "cabin"],
    }
    assert "ctx" not in schema["properties"]


def test_a_property_named_title_survives_title_stripping():
    def f(title: str) -> str:
        """Set the title."""
        return title
    assert schema_for(f)[1]["properties"] == {"title": {"type": "string"}}


def test_docstring_without_args_and_with_other_sections():
    assert parse_docstring(None) == ("", {})
    assert parse_docstring("Just a summary.") == ("Just a summary.", {})
    summary, args = parse_docstring("Sum.\n\nRaises:\n    ValueError: never\n")
    assert summary == "Sum." and args == {}


def test_duplicate_names_raise():
    tools = ToolRegistry()

    @tools.tool
    def a() -> str:
        """A."""
        return "a"

    with pytest.raises(ValueError, match="already registered"):
        tools.add(Tool("a", "again", {"type": "object", "properties": {}}, lambda: "x"))
    with pytest.raises(ValueError, match="already registered"):
        tools.add_provider_tool({"type": "web_search_20260209", "name": "a"})
    tools.add_provider_tool({"type": "web_search_20260209", "name": "web_search"})

    with pytest.raises(ValueError, match="already registered"):
        @tools.tool(name="web_search")
        def b() -> str:
            return "b"
    with pytest.raises(ValueError, match="a 'type'"):
        tools.add_provider_tool({"name": "x"})


def registry() -> ToolRegistry:
    tools = ToolRegistry()

    @tools.tool
    def lookup(query: str) -> str:
        """Look something up.

        Args:
            query: The search.
        """
        return query

    @tools.tool(available=lambda ctx: bool(ctx and ctx.get("google")))
    def calendar(day: str) -> str:
        """Read the calendar."""
        return day

    return tools


def test_specs_render_the_same_tools_in_each_format_and_hide_unavailable_ones():
    tools = registry()
    a = tools.specs("anthropic", {"google": True})
    o = tools.specs("openai", {"google": True})
    assert [t["name"] for t in a] == [t["function"]["name"] for t in o] == ["lookup", "calendar"]
    for at, ot in zip(a, o, strict=True):
        assert ot["type"] == "function"
        assert at["description"] == ot["function"]["description"]
        assert at["input_schema"] == ot["function"]["parameters"]
    assert [t["name"] for t in tools.specs("anthropic")] == ["lookup"]
    assert [t["function"]["name"] for t in tools.specs("openai", {"google": False})] == ["lookup"]
    with pytest.raises(ValueError, match="backend must be"):
        tools.specs("gemini")


def test_provider_tool_only_in_the_anthropic_rendering():
    tools = registry()
    spec = {"type": "web_search_20260209", "name": "web_search", "max_uses": 3}
    tools.add_provider_tool(spec)
    assert tools.has_provider_tools and len(tools) == 3
    assert tools.specs("anthropic")[-1] == spec
    with pytest.raises(ValueError, match="only on the Anthropic backend"):
        tools.specs("openai")
    with pytest.raises(ValueError, match="only on the Anthropic backend"):
        Agent(FakeLLM([], backend="openrouter"), tools)
    Agent(FakeLLM([], backend="anthropic"), tools)   # fine on Anthropic


def test_explicit_schema_and_description():
    tools = ToolRegistry()
    schema = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 0}}, "required": ["n"]}

    @tools.tool(name="count", description="Count.", parameters=schema)
    def count_things(n: int) -> int:
        return n

    assert tools.specs("anthropic") == [{"name": "count", "description": "Count.", "input_schema": schema}]
    assert tools.validate("count", {"n": "3"}) == {"n": 3}
    assert count_things(2) == 2     # the decorator returns the function unchanged
    assert "count" in tools and tools.get("missing") is None


def test_kwargs_tools_accept_extra_arguments_and_positional_only_is_rejected():
    tools = ToolRegistry()

    @tools.tool
    def anything(a: str, **rest) -> str:
        return a

    assert tools.validate("anything", {"a": "x", "b": 1}) == {"a": "x", "b": 1}
    with pytest.raises(TypeError, match="by keyword"):
        @tools.tool
        def pos(a: str, /) -> str:
            return a


def pending(tool: str, payload: dict, user: str | None = "bryan") -> Pending:
    return Pending("id1", "act", tool, payload, "d", user, 0.0, 10.0, "processing")


def test_run_approved_passes_ctx_and_requires_it_when_it_has_no_default():
    tools = ToolRegistry()
    seen = []

    @tools.tool(action="mail.send")
    def send(to: str, *, ctx) -> str:
        seen.append((to, ctx))
        return "sent"

    @tools.tool(action="mail.draft")
    def draft(to: str, *, ctx=None) -> str:
        seen.append((to, ctx))
        return "drafted"

    assert tools.run_approved(pending("send", {"to": "ana"}), ctx={"user": "bryan"}) == "sent"
    assert seen == [("ana", {"user": "bryan"})]
    with pytest.raises(TypeError, match="needs ctx"):
        tools.run_approved(pending("send", {"to": "ana"}))
    assert len(seen) == 1
    assert tools.run_approved(pending("draft", {"to": "bo"})) == "drafted"
    assert seen[-1] == ("bo", None)
    with pytest.raises(LookupError):
        tools.run_approved(pending("nope", {}))
    with pytest.raises(ValueError, match="to: Field required"):
        tools.run_approved(pending("send", {}), ctx=1)


FORBIDDEN = {"openai", "fastapi", "starlette", "slack", "slack_sdk", "slack_bolt", "langchain", "langchain_core",
             "langgraph", "llama_index", "crewai", "autogen", "claude_agent_sdk", "anthropic"}


def test_package_imports_no_framework_sdk_or_web_library():
    src = Path(__file__).resolve().parents[1] / "src" / "naip" / "agent_kit"
    files = sorted(src.glob("*.py"))
    assert len(files) >= 5
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN, f"{path.name} imports {name}"
