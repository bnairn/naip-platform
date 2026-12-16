"""Tools and the registry: JSON schemas from type hints and `Args:` docstrings, validated arguments, both formats.

    tools = ToolRegistry()

    @tools.tool
    def search_work(query: str, label: str = "") -> str:
        \"\"\"Semantic search across the work graph.

        Args:
            query: What to look for, in natural language.
            label: Optional node label to restrict the search.
        \"\"\"

    @tools.tool(action="slack.dm", describe=lambda a: f"DM {a['name']}")
    def send_dm(name: str, text: str, *, ctx) -> str: ...     # guarded: runs only after approval

A keyword-only parameter named `ctx` receives the run's context and is left out of the schema. Arguments the
model sends are validated against the function's signature before the tool runs; validation errors name the
field, never the value.
"""

from __future__ import annotations

import inspect
import re
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

if TYPE_CHECKING:
    from naip.agent_kit.approvals import Pending

BACKENDS = ("anthropic", "openai")
_MISSING: Any = object()


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict                                   # JSON schema (an object)
    fn: Callable[..., Any]                             # str, or dict/list (JSON-encoded for the model)
    action: str | None = None                          # set: guarded when the gate lists it (or no gate exists)
    available: Callable[[Any], bool] | None = None     # hides the tool for one run when it returns False
    describe: Callable[[dict], str] | None = None      # one line for the approval request


@dataclass(frozen=True)
class _Entry:
    tool: Tool
    args: type[BaseModel]       # validates the model's arguments against fn's signature
    ctx: str | None             # None (no ctx parameter), "optional" or "required"


# ---------------------------------------------------------------------------------------------- schemas

_SECTION_RE = re.compile(r"^(Args|Arguments|Parameters|Returns?|Yields?|Raises|Examples?|Notes?):\s*$")
_ARG_RE = re.compile(r"^(\*{0,2}\w+)\s*(?:\([^)]*\))?\s*:\s*(.*)$")


def parse_docstring(doc: str | None) -> tuple[str, dict[str, str]]:
    """A Google-style docstring -> (summary, {argument: description})."""
    lines = inspect.cleandoc(doc or "").splitlines()
    summary: list[str] = []
    args: dict[str, str] = {}
    section, current, base_indent = None, None, None
    for line in lines:
        header = _SECTION_RE.match(line.strip()) if not line.startswith((" ", "\t")) else None
        if header:
            section, current, base_indent = header.group(1), None, None
            continue
        if section is None:
            summary.append(line)
            continue
        if section not in ("Args", "Arguments", "Parameters") or not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if base_indent is None:
            base_indent = indent
        m = _ARG_RE.match(line.strip())
        if indent <= base_indent and m:
            current = m.group(1).lstrip("*")
            args[current] = m.group(2).strip()
        elif current is not None:
            args[current] = f"{args[current]} {line.strip()}".strip()
    return "\n".join(summary).strip(), args


def _strip_titles(schema: Any, *, properties: bool = False) -> Any:
    """pydantic's schema minus its auto-generated "title" keys (a property *named* title is kept)."""
    if isinstance(schema, dict):
        return {k: _strip_titles(v, properties=(k in ("properties", "$defs") and not properties))
                for k, v in schema.items() if properties or k != "title"}
    if isinstance(schema, list):
        return [_strip_titles(v) for v in schema]
    return schema


def _signature_model(fn: Callable[..., Any], name: str, docs: dict[str, str]) -> tuple[type[BaseModel], str | None]:
    sig = inspect.signature(fn)
    try:
        hints = typing.get_type_hints(fn, include_extras=True)
    except Exception:  # noqa: BLE001 - an unresolvable annotation falls back to Any
        hints = {}
    fields: dict[str, Any] = {}
    ctx: str | None = None
    extra = "forbid"
    for p in sig.parameters.values():
        if p.name == "ctx" and p.kind is inspect.Parameter.KEYWORD_ONLY:
            ctx = "required" if p.default is inspect.Parameter.empty else "optional"
            continue
        if p.kind is inspect.Parameter.VAR_KEYWORD:
            extra = "allow"
            continue
        if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.POSITIONAL_ONLY):
            raise TypeError(f"tool {name!r}: parameter {p.name!r} can't be passed by keyword")
        default = ... if p.default is inspect.Parameter.empty else p.default
        fields[p.name] = (hints.get(p.name, Any), Field(default, description=docs.get(p.name)))
    model = create_model(f"{name}_arguments", __config__=ConfigDict(extra=extra), **fields)
    return model, ctx


def schema_for(fn: Callable[..., Any], name: str | None = None) -> tuple[str, dict]:
    """(description, JSON schema) for a function, from its type hints and `Args:` docstring."""
    summary, docs = parse_docstring(fn.__doc__)
    model, _ = _signature_model(fn, name or fn.__name__, docs)
    schema = _strip_titles(model.model_json_schema())
    schema.setdefault("properties", {})
    return summary, schema


def validation_message(err: ValidationError) -> str:
    """Field names and what was wrong, never the value the model sent."""
    parts = []
    for e in err.errors(include_input=False, include_url=False, include_context=False):
        loc = ".".join(str(x) for x in e["loc"]) or "arguments"
        parts.append(f"{loc}: {e['msg']}")
    return "Invalid arguments: " + "; ".join(parts) + "."


# ---------------------------------------------------------------------------------------------- registry

class ToolRegistry:
    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._provider: list[dict] = []

    # -- registration
    def tool(self, fn: Callable[..., Any] | None = None, *, name: str | None = None, action: str | None = None,
             available: Callable[[Any], bool] | None = None, describe: Callable[[dict], str] | None = None,
             description: str | None = None, parameters: dict | None = None) -> Any:
        """Decorator. Bare (`@tools.tool`) or with options (`@tools.tool(action="slack.dm")`).

        `parameters` replaces the generated JSON schema (arguments are still checked against the signature).
        Returns the function unchanged."""
        def register(f: Callable[..., Any]) -> Callable[..., Any]:
            summary, schema = schema_for(f, name or f.__name__)
            self.add(Tool(name=name or f.__name__, description=description if description is not None else summary,
                          parameters=parameters if parameters is not None else schema, fn=f, action=action,
                          available=available, describe=describe))
            return f
        return register(fn) if fn is not None else register

    def add(self, tool: Tool) -> None:
        """Register a Tool. Raises ValueError on a duplicate name."""
        if tool.name in self._names():
            raise ValueError(f"a tool named {tool.name!r} is already registered")
        _, docs = parse_docstring(tool.fn.__doc__)
        model, ctx = _signature_model(tool.fn, tool.name, docs)
        self._entries[tool.name] = _Entry(tool, model, ctx)

    def add_provider_tool(self, spec: dict) -> None:
        """A server tool passed through unchanged, e.g. {"type": "web_search_20260209", "name": "web_search"}.

        Anthropic backend only: specs("openai") and Agent(...) on an OpenAI-compatible LLM raise."""
        if not isinstance(spec, dict) or "type" not in spec:
            raise ValueError("a provider tool is a dict with a 'type'")
        if spec.get("name") and spec["name"] in self._names():
            raise ValueError(f"a tool named {spec['name']!r} is already registered")
        self._provider.append(dict(spec))

    # -- reading
    def _names(self) -> set[str]:
        return set(self._entries) | {p["name"] for p in self._provider if p.get("name")}

    @property
    def has_provider_tools(self) -> bool:
        return bool(self._provider)

    def __contains__(self, name: object) -> bool:
        return name in self._entries

    def __len__(self) -> int:
        return len(self._entries) + len(self._provider)

    def get(self, name: str) -> Tool | None:
        entry = self._entries.get(name)
        return entry.tool if entry else None

    def available(self, ctx: Any = None) -> list[Tool]:
        """The client tools offered for a run with this context, in registration order."""
        return [e.tool for e in self._entries.values() if e.tool.available is None or e.tool.available(ctx)]

    def specs(self, backend: str, ctx: Any = None) -> list[dict]:
        """Tool definitions for "anthropic" (Messages API) or "openai" (chat completions)."""
        return self._specs(backend, self.available(ctx))

    def _specs(self, backend: str, tools: list[Tool]) -> list[dict]:
        if backend not in BACKENDS:
            raise ValueError(f"backend must be one of {BACKENDS}, not {backend!r}")
        if backend == "openai" and self._provider:
            raise ValueError("provider tools (e.g. web search) work only on the Anthropic backend")
        if backend == "anthropic":
            return [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                    for t in tools] + [dict(p) for p in self._provider]
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.parameters}} for t in tools]

    # -- running
    def validate(self, name: str, arguments: dict) -> dict:
        """Checked keyword arguments for the tool. Raises ValidationError."""
        entry = self._entries[name]
        parsed = entry.args.model_validate(arguments)
        kwargs = {k: getattr(parsed, k) for k in type(parsed).model_fields}
        kwargs.update(parsed.model_extra or {})
        return kwargs

    def invoke(self, name: str, kwargs: dict, ctx: Any = _MISSING) -> Any:
        """Call the tool with already-validated arguments. `ctx` goes to a keyword-only `ctx` parameter."""
        entry = self._entries[name]
        if entry.ctx is not None:
            if ctx is not _MISSING:
                kwargs = {**kwargs, "ctx": ctx}
            elif entry.ctx == "required":
                raise TypeError(f"tool {name!r} needs ctx; pass it with ctx=...")
        return entry.tool.fn(**kwargs)

    def run_approved(self, pending: Pending, *, ctx: Any = _MISSING) -> Any:
        """Run the tool an approved Pending names, with its stored payload. The app rebuilds `ctx` (for
        example from `pending.user`); a tool whose keyword-only `ctx` has no default raises without it."""
        if pending.tool not in self._entries:
            raise LookupError(f"no tool named {pending.tool!r} is registered")
        try:
            kwargs = self.validate(pending.tool, pending.payload)
        except ValidationError as e:
            raise ValueError(validation_message(e)) from None
        return self.invoke(pending.tool, kwargs, ctx)
