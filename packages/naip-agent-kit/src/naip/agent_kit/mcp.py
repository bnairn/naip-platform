"""A Streamable HTTP MCP client and `add_mcp_tools`, which puts an allowlist of a server's tools in a ToolRegistry.

    from naip.agent_kit import ToolRegistry
    from naip.agent_kit.mcp import MCPClient, MCPError, add_mcp_tools

    client = MCPClient(url, headers={"Authorization": f"Bearer {token}"}, timeout=60.0, name="app")
    added = add_mcp_tools(registry, client,
                          allow={"search": "Search the pages shared with the app. Args: query."},
                          prefix="notes_", pin={"search": "sha256:..."})

Only server tools named in `allow` are registered, each with the app's description. No server-written text reaches
the tool list: `parameters` are rebuilt from structural schema keys only, and a tool whose schema carries free text
where a name or enum value should be is skipped. Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from naip.agent_kit.tools import Tool, ToolRegistry

PROTOCOL_VERSION = "2025-06-18"
_log = logging.getLogger("naip.agent_kit.mcp")

# post(url, body, headers, timeout) -> (status, response headers, response body). Replaces the network in tests.
Post = Callable[[str, bytes, dict, float], tuple[int, Mapping[str, str], bytes]]


class MCPError(Exception):
    """A failed MCP exchange. `kind` is a short fixed label; messages never hold headers, tokens or payloads."""

    def __init__(self, kind: str, message: str | None = None) -> None:
        super().__init__(message or kind)
        self.kind = kind


class MCPArgumentError(MCPError):
    """Arguments outside the tool's rebuilt `properties`, or missing a `required` key. The server isn't called."""


class MCPToolError(MCPError):
    """The server answered the call with `isError: true`."""


@dataclass(frozen=True)
class MCPResult:
    text: str                  # the text content blocks, joined with newlines
    structured: Any = None     # `structuredContent`, when the server sent it
    is_error: bool = False


# ---------------------------------------------------------------------------------------------- client

MAX_BODY_BYTES = 8 * 1024 * 1024    # a response body over this raises `bad_response` before it's all in memory


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: urllib would turn the POST into a GET to the new URL and copy `Authorization` with it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _urllib_post(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, Mapping[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            data = resp.read(MAX_BODY_BYTES + 1)
            if len(data) > MAX_BODY_BYTES:
                raise MCPError("bad_response", f"The MCP server sent a body over {MAX_BODY_BYTES} bytes.")
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, data
    except urllib.error.HTTPError as e:   # 4xx, 5xx and the 3xx `_NoRedirect` refused; the body isn't used
        e.close()
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, b""


class MCPClient:
    """One MCP server over Streamable HTTP (protocol 2025-06-18). Thread-safe: parallel callers share a session."""

    def __init__(self, url: str, *, headers: Mapping[str, str] | None = None, timeout: float = 60.0,
                 name: str = "naip-agent-kit", version: str = "0", post: Post | None = None) -> None:
        self.url = url
        self.timeout = timeout
        self._headers = dict(headers or {})
        self._client_info = {"name": name, "version": version}
        self._post = post or _urllib_post
        self._lock = threading.Lock()          # guards the session
        self._ids = 0
        self._id_lock = threading.Lock()
        self._ready = False
        self._session: str | None = None
        self._protocol = PROTOCOL_VERSION

    def __repr__(self) -> str:              # never the headers
        return f"MCPClient(timeout={self.timeout})"

    # -- public
    def list_tools(self) -> list[dict]:
        """Every tool the server lists (follows `nextCursor`, up to 50 pages)."""
        tools: list[dict] = []
        cursor = None
        for _ in range(50):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools += [t for t in result.get("tools") or [] if isinstance(t, dict)]
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> MCPResult:
        result = self._request("tools/call", {"name": name, "arguments": dict(arguments or {})})
        blocks = result.get("content") or []
        text = "\n".join(b["text"] for b in blocks
                         if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str))
        return MCPResult(text, result.get("structuredContent"), bool(result.get("isError")))

    # -- session
    def _next_id(self) -> int:
        with self._id_lock:
            self._ids += 1
            return self._ids

    def _ensure_session(self) -> tuple[str | None, str]:
        """The open session's (id, protocol version), opening one first if needed. Read under the lock, so a
        caller never sees a session that's half reopened."""
        with self._lock:
            if self._ready:
                return self._session, self._protocol
            status, headers, body = self._send({"jsonrpc": "2.0", "id": self._next_id(), "method": "initialize",
                                                "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                                           "clientInfo": self._client_info}}, None, None)
            result = self._parse(status, headers, body)
            version = result.get("protocolVersion")
            protocol = version if isinstance(version, str) and version else PROTOCOL_VERSION
            session = headers.get("mcp-session-id") or None
            status, headers, body = self._send({"jsonrpc": "2.0", "method": "notifications/initialized"},
                                               session, protocol)
            if not 200 <= status < 300:
                raise self._http_error(status)
            self._session,self._protocol, self._ready = session, protocol, True
            return session, protocol

    def _request(self, method: str, params: dict) -> dict:
        for attempt in (1, 2):
            session, protocol = self._ensure_session()
            status, headers, body = self._send({"jsonrpc": "2.0", "id": self._next_id(), "method": method,
                                                "params": params}, session, protocol)
            if status == 404 and session is not None:
                if attempt == 2:
                    break
                with self._lock:                   # the session expired: open a new one, once
                    if self._session == session:
                        self._ready = False
                continue
            return self._parse(status, headers, body)
        raise MCPError("session_expired", "The MCP session expired again after reopening it.")

    def _send(self, message: dict, session: str | None,
              protocol: str | None) -> tuple[int, Mapping[str, str], bytes]:
        headers = {**self._headers, "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if protocol:
            headers["MCP-Protocol-Version"] = protocol
        if session:
            headers["Mcp-Session-Id"] = session
        try:
            status, resp_headers, body = self._post(self.url, json.dumps(message).encode(), headers, self.timeout)
        except MCPError:
            raise
        except Exception as e:  # noqa: BLE001 - only the exception type: messages can echo the URL
            raise MCPError("network", f"MCP request failed ({type(e).__name__}).") from None
        return status, {str(k).lower(): v for k, v in (resp_headers or {}).items()}, body or b""

    # -- responses
    @staticmethod
    def _http_error(status: int) -> MCPError:
        if status in (401, 403):
            return MCPError("unauthorized", f"The MCP server refused the credentials (HTTP {status}).")
        return MCPError(f"http_{status}", f"The MCP server answered HTTP {status}.")

    def _parse(self, status: int, headers: Mapping[str, str], body: bytes) -> dict:
        if not 200 <= status < 300:            # a 3xx too: redirects aren't followed
            raise self._http_error(status)
        ctype = headers.get("content-type", "")
        try:
            text = body.decode("utf-8")
            messages = _sse_messages(text) if "text/event-stream" in ctype else [json.loads(text)]
        except (UnicodeDecodeError, ValueError):
            raise MCPError("bad_response", "The MCP server sent a body that isn't JSON-RPC.") from None
        for msg in messages:
            if isinstance(msg, dict) and ("result" in msg or "error" in msg):
                if "error" in msg:
                    code = msg["error"].get("code") if isinstance(msg["error"], dict) else None
                    if not isinstance(code, int) or isinstance(code, bool):   # a server could put text in `code`
                        code = "without an integer code"
                    raise MCPError("rpc_error", f"The MCP server returned JSON-RPC error {code}.")
                return msg["result"] if isinstance(msg["result"], dict) else {}
        raise MCPError("bad_response", "The MCP server sent no JSON-RPC result.")


def _sse_messages(text: str) -> list:
    """The JSON payload of each event in a text/event-stream body."""
    out, data = [], []
    for line in text.replace("\r\n", "\n").split("\n") + [""]:
        if not line:
            if data:
                out.append(json.loads("\n".join(data)))
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    return out


# ---------------------------------------------------------------------------------------------- schemas

_TYPES = {"object", "string", "integer", "number", "boolean", "array", "null"}
_ENUM_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def _number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


def _structural(schema: Any, where: str) -> dict:
    """The structural keys of one schema level; raises ValueError (naming the problem, not the text)."""
    if not isinstance(schema, dict):
        return {}
    out: dict[str, Any] = {}
    t = schema.get("type")
    if isinstance(t, str) and t in _TYPES:
        out["type"] = t
    elif isinstance(t, list) and t and all(isinstance(x, str) and x in _TYPES for x in t):
        out["type"] = list(t)
    elif t is not None:
        raise ValueError(f"unsupported type at {where}")
    props = schema.get("properties")
    if isinstance(props, dict):
        out["properties"] = {}
        for name, sub in props.items():
            if not isinstance(name, str) or not _NAME_RE.match(name):
                raise ValueError(f"a property name at {where} isn't an identifier")
            out["properties"][name] = _structural(sub, f"{where}.{name}")
        required = schema.get("required")
        if isinstance(required, list):
            out["required"] = [r for r in required if isinstance(r, str) and r in out["properties"]]
    if isinstance(schema.get("items"), dict):
        out["items"] = _structural(schema["items"], f"{where}[]")
    enum = schema.get("enum")
    if isinstance(enum, list):
        for v in enum:
            if not isinstance(v, str | int | float | bool) or (isinstance(v, str) and not _ENUM_RE.match(v)):
                raise ValueError(f"a free-text or unsupported enum value at {where}")
        out["enum"] = list(enum)
    for key in ("minimum", "maximum"):
        if _number(schema.get(key)):
            out[key] = schema[key]
    if schema.get("additionalProperties") is False:
        out["additionalProperties"] = False
    return out


def structural_schema(input_schema: Any) -> dict:
    """A tool's `inputSchema` rebuilt from structural keys only, as an object schema. Every other key
    (`description`, `title`, `examples`, `default`, `$comment`, `$ref`, `anyOf`, ...) is dropped at every level.

    Raises ValueError for a property name that isn't an identifier or a string enum value outside
    `^[A-Za-z0-9_.-]{1,40}$`: those are server-written text in the tool list."""
    out = _structural(input_schema if isinstance(input_schema, dict) else {}, "inputSchema")
    if out.get("type", "object") != "object":
        raise ValueError("inputSchema isn't an object schema")
    out["type"] = "object"
    out.setdefault("properties", {})
    return out


def schema_pin(input_schema: Any) -> str:
    """`sha256:<hex>` of the rebuilt structural schema in canonical JSON. Wording changes don't move it; an added,
    renamed or retyped property does."""
    canonical = json.dumps(structural_schema(input_schema), sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


# ---------------------------------------------------------------------------------------------- registry

def _is_write(tool: dict) -> bool:
    ann = tool.get("annotations")
    return isinstance(ann, dict) and (ann.get("readOnlyHint") is False or ann.get("destructiveHint") is True)


def _check_arguments(server_name: str, schema: dict, kwargs: dict) -> None:
    extra = sorted(k for k in kwargs if k not in schema["properties"])
    missing = [k for k in schema.get("required", []) if k not in kwargs]
    if extra or missing:
        parts = ([f"unexpected {', '.join(extra)}"] if extra else []) + (
            [f"missing {', '.join(missing)}"] if missing else [])
        raise MCPArgumentError("invalid_arguments", f"Invalid arguments for {server_name}: {'; '.join(parts)}.")


def _make_fn(client: MCPClient, server_name: str, schema: dict, max_result_chars: int) -> Callable[..., str]:
    def call(**kwargs: Any) -> str:
        _check_arguments(server_name, schema, kwargs)
        result = client.call_tool(server_name, kwargs)
        if result.is_error:
            raise MCPToolError("tool_error", f"The MCP tool {server_name} reported an error.")
        text = result.text
        if not text and result.structured is not None:
            text = json.dumps(result.structured, ensure_ascii=False)
        return text[:max_result_chars]
    return call


def add_mcp_tools(registry: ToolRegistry, client: MCPClient, *, allow: Mapping[str, str], prefix: str = "",
                  available: Callable[[Any], bool] | None = None, max_result_chars: int = 20_000,
                  pin: Mapping[str, str] | None = None, action: Mapping[str, str] | None = None,
                  describe: Mapping[str, Callable[[dict], str]] | None = None) -> list[str]:
    """Register the server tools named in `allow` ({server name: app-written description}) as `prefix + name`.

    A tool is skipped, and logged by name, when the server doesn't list it, its schema has a non-identifier
    property name or a free-text enum value, its `pin` (see `schema_pin`) doesn't match, or it is annotated
    `readOnlyHint: false` or `destructiveHint: true` and `action` has no entry for it. A tool with an `action`
    entry is guarded like any `@tools.tool(action=...)`. Returns the registered names, in `allow` order.

    The tool checks arguments against the rebuilt `properties` and `required` before calling the server. A failure
    reaches the model as `The tool failed (<type>).` and the log as the tool name and type, never the arguments or
    the result. Results are cut to `max_result_chars`."""
    pin, action, describe = dict(pin or {}), dict(action or {}), dict(describe or {})
    listed = {t.get("name"): t for t in client.list_tools() if isinstance(t.get("name"), str)}
    added: list[str] = []
    for server_name, description in allow.items():
        tool = listed.get(server_name)
        if tool is None:
            _log.warning("mcp tool %s skipped (not_listed)", server_name)
            continue
        try:
            schema = structural_schema(tool.get("inputSchema"))
        except ValueError:
            _log.warning("mcp tool %s skipped (unsafe_schema)", server_name)
            continue
        if server_name in pin and schema_pin(schema) != pin[server_name]:
            _log.warning("mcp tool %s skipped (pin_mismatch)", server_name)
            continue
        if _is_write(tool) and server_name not in action:
            _log.warning("mcp tool %s skipped (write_without_action)", server_name)
            continue
        name = prefix + server_name
        registry.add(Tool(name=name, description=description, parameters=schema,
                          fn=_make_fn(client, server_name, schema, max_result_chars),
                          action=action.get(server_name), available=available, describe=describe.get(server_name)))
        added.append(name)
    return added
