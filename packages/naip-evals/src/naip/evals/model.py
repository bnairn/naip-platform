"""Cases, check results and the suite report.

Dataclasses, same as naip-cost and naip-llm's ``Result``: the harness has no runtime dependencies, and a
report is plain data a CI log can print.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from naip.evals._util import jsonable, usd


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"name": self.name, "arguments": jsonable(self.arguments)}
        if self.id is not None:
            data["id"] = self.id
        return data


@dataclass(frozen=True)
class TokenTotals:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens

    @property
    def prompt(self) -> int:
        """Uncached input plus cache reads and writes: the prompt-side total."""
        return self.input_tokens + self.cache_read_tokens + self.cache_write_tokens

    def to_dict(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens, "cache_write_tokens": self.cache_write_tokens,
                "total": self.total}


@dataclass(frozen=True)
class CallView:
    """One case, normalised so checks can read a ``naip.llm.Result``, a ``naip.cost.Usage``, a dict or a string.

    ``request`` is the outgoing payload (SDK kwargs, or whatever the target returned when that is the request).
    Prompt text stays on the case input; it is not copied into the suite report.
    """

    text: str = ""
    model: str | None = None
    models: tuple[str, ...] = ()
    usage_present: bool = False
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: float = 0.0
    request: Any = None
    tool_calls: tuple[ToolCall, ...] = ()
    telemetry_text: str = ""
    parsed: Any = None

    @property
    def tokens(self) -> TokenTotals:
        return TokenTotals(self.input_tokens, self.output_tokens, self.cache_read_tokens, self.cache_write_tokens)


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "message": self.message,
                "details": jsonable(self.details)}


@runtime_checkable
class Check(Protocol):
    """A predicate over one case. Any object with ``name`` and ``run(observation)`` is a check.

    ``run`` may return a ``CheckResult``, or a bool, a ``"pass"`` / ``"fail: ..."`` string, or
    ``{"pass": bool, "reason": str}``. A callable with no ``run`` method is wrapped as a ``CustomCheck``.
    """

    name: str

    def run(self, obs: Observation) -> CheckResult | Any: ...


@dataclass
class EvalCase:
    """One regression.

    Pass ``target`` (sync or async, called with ``input`` when it is not ``None``) or a recorded
    ``response``, not both. ``recorder`` is a ``Recording`` or anything with a ``.calls`` list; calls
    appended while the target runs are the outgoing request the cache checks read.
    """

    id: str
    checks: list[Any] = field(default_factory=list)
    name: str = ""
    description: str = ""
    input: Any = None
    target: Callable[..., Any] | None = None
    response: Any = None
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    recorder: Any = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("EvalCase id must be a non-empty string")
        if not self.name:
            self.name = self.id
        self.checks = list(self.checks)
        self.tags = list(self.tags)
        self.metadata = dict(self.metadata)


@dataclass(frozen=True)
class Observation:
    """What a check sees after the target has run (or after a recorded response was loaded)."""

    case: EvalCase
    output: Any
    captured: Any
    error: str | None
    latency_ms: float
    view: CallView


@dataclass(frozen=True)
class CaseResult:
    id: str
    name: str
    status: str  # passed | failed | skipped
    checks: tuple[CheckResult, ...] = ()
    error: str | None = None
    latency_ms: float = 0.0
    cost_usd: float | None = None
    tokens: TokenTotals = field(default_factory=TokenTotals)
    tags: tuple[str, ...] = ()
    description: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.status == "passed"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id, "name": self.name, "status": self.status, "passed": self.passed,
            "latency_ms": self.latency_ms, "cost_usd": self.cost_usd, "tokens": self.tokens.to_dict(),
            "tags": list(self.tags), "checks": [c.to_dict() for c in self.checks],
        }
        if self.description:
            data["description"] = self.description
        if self.error:
            data["error"] = self.error
        if self.metadata:
            data["metadata"] = jsonable(self.metadata)
        return data


@dataclass(frozen=True)
class SuiteReport:
    """The result of one ``run_suite``. ``passed`` is true only when every case passed.

    An empty selection fails closed: a tag filter that matches nothing is not a green build.
    ``assert_passed()`` raises ``AssertionError`` with the markdown report, which pytest shows as the failure.
    """

    cases: tuple[CaseResult, ...] = ()

    @property
    def passed_count(self) -> int:
        return sum(1 for c in self.cases if c.status == "passed")

    @property
    def failed_count(self) -> int:
        return sum(1 for c in self.cases if c.status == "failed")

    @property
    def skipped_count(self) -> int:
        return sum(1 for c in self.cases if c.status == "skipped")

    @property
    def passed(self) -> bool:
        return bool(self.cases) and all(c.status == "passed" for c in self.cases)

    @property
    def latency_ms(self) -> float:
        return round(sum(c.latency_ms for c in self.cases if c.status != "skipped"), 3)

    @property
    def cost_usd(self) -> float | None:
        vals = [c.cost_usd for c in self.cases if c.cost_usd is not None and c.status != "skipped"]
        if not vals:
            return None
        return round(sum(vals), 8)

    @property
    def tokens(self) -> TokenTotals:
        ran = [c for c in self.cases if c.status != "skipped"]
        return TokenTotals(
            sum(c.tokens.input_tokens for c in ran),
            sum(c.tokens.output_tokens for c in ran),
            sum(c.tokens.cache_read_tokens for c in ran),
            sum(c.tokens.cache_write_tokens for c in ran),
        )

    def assert_passed(self) -> None:
        """Fail the calling test when the suite did not pass. No-op when it did."""
        if not self.passed:
            raise AssertionError(self.to_markdown())

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "skipped_count": self.skipped_count,
            "case_count": len(self.cases),
            "latency_ms": self.latency_ms,
            "cost_usd": self.cost_usd,
            "tokens": self.tokens.to_dict(),
            "cases": [c.to_dict() for c in self.cases],
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    def to_markdown(self) -> str:
        state = "passed" if self.passed else "failed"
        cost = usd(self.cost_usd) if self.cost_usd is not None else "no cost"
        tokens = self.tokens
        lines = [
            f"# eval suite: {state}",
            "",
            (f"{self.passed_count} passed, {self.failed_count} failed, {self.skipped_count} skipped "
             f"({len(self.cases)} cases). {cost}, {tokens.total} tokens, {self.latency_ms:.1f} ms."),
            "",
        ]
        if not self.cases:
            lines.append("No cases ran. An empty suite fails closed (check the tag filter).")
            return "\n".join(lines) + "\n"
        lines.extend(["| case | result | detail |", "|---|---|---|"])
        for case in self.cases:
            detail = case.error or "; ".join(c.message for c in case.checks if not c.passed) or "ok"
            detail = detail.replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {case.id} | {case.status} | {detail} |")
        failed = [c for c in self.cases if c.status != "passed"]
        if failed:
            lines.append("")
            for case in failed:
                lines.append(f"## {case.id}")
                if case.description:
                    lines.append(case.description)
                if case.error:
                    lines.append(f"- error: {case.error}")
                for check in case.checks:
                    mark = "pass" if check.passed else "fail"
                    lines.append(f"- {mark} `{check.name}`: {check.message}")
                lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def __str__(self) -> str:
        return self.to_markdown()
