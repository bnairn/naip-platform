"""Run an :class:`EvalSuite`. Sync and async targets, tag filters, fail-fast.

Exceptions from a target become a failed case. Exceptions from a check become a failed check. The suite
always returns a :class:`SuiteReport`.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Sequence
from typing import Any

from naip.evals.checks import CustomCheck, verdict
from naip.evals.model import CaseResult, CheckResult, EvalCase, Observation, SuiteReport
from naip.evals.record import Recording
from naip.evals.view import build_view


class EvalSuite:
    """A list of cases. ``run`` / ``run_async`` return a :class:`SuiteReport`."""

    def __init__(self, cases: Sequence[EvalCase]) -> None:
        self.cases = list(cases)

    def run(self, *, tags: Sequence[str] | str | None = None, fail_fast: bool = False) -> SuiteReport:
        return run_suite(self.cases, tags=tags, fail_fast=fail_fast)

    async def run_async(self, *, tags: Sequence[str] | str | None = None, fail_fast: bool = False) -> SuiteReport:
        return await run_suite_async(self.cases, tags=tags, fail_fast=fail_fast)


def run_suite(cases: Sequence[EvalCase], *, tags: Sequence[str] | str | None = None,
              fail_fast: bool = False) -> SuiteReport:
    """Run ``cases``. An async target is driven with ``asyncio.run`` when no loop is running.

    Inside a running loop, use :func:`run_suite_async` (or ``await suite.run_async()``).
    """
    return _collect(list(cases), tags, fail_fast, lambda case: _finish(case))


async def run_suite_async(cases: Sequence[EvalCase], *, tags: Sequence[str] | str | None = None,
                          fail_fast: bool = False) -> SuiteReport:
    """Like :func:`run_suite`, awaiting async targets on the current loop. Sync targets run inline."""
    selected = _select(list(cases), tags)
    results: list[CaseResult] = []
    for index, case in enumerate(selected):
        result = await _execute_async(case)
        results.append(result)
        if fail_fast and result.status == "failed":
            results.extend(_skipped(rest) for rest in selected[index + 1:])
            break
    return SuiteReport(tuple(results))


def _collect(cases: list[EvalCase], tags: Sequence[str] | str | None, fail_fast: bool, execute) -> SuiteReport:
    selected = _select(cases, tags)
    results: list[CaseResult] = []
    for index, case in enumerate(selected):
        result = execute(case)
        results.append(result)
        if fail_fast and result.status == "failed":
            results.extend(_skipped(rest) for rest in selected[index + 1:])
            break
    return SuiteReport(tuple(results))


def _select(cases: Sequence[EvalCase], tags: Sequence[str] | str | None) -> list[EvalCase]:
    if tags is None:
        return list(cases)
    want = {tags} if isinstance(tags, str) else set(tags)
    return [case for case in cases if want.intersection(case.tags)]


def _calls(recorder: Any) -> list[Any] | None:
    if recorder is None:
        return None
    if isinstance(recorder, Recording):
        return recorder.calls
    calls = getattr(recorder, "calls", None)
    return calls if isinstance(calls, list) else None


def _captured_since(recorder: Any, before: int) -> Any:
    calls = _calls(recorder)
    if not calls or len(calls) <= before:
        return None
    return calls[-1]


def _invoke(case: EvalCase, *, awaitable: bool) -> Any:
    if case.response is not None and case.target is not None:
        raise ValueError(f"EvalCase {case.id!r}: pass target or response, not both")
    if case.response is None and case.target is None:
        raise ValueError(f"EvalCase {case.id!r}: pass a target or a recorded response")
    if case.response is not None:
        return case.response
    assert case.target is not None
    result = case.target() if case.input is None else case.target(case.input)
    if not inspect.iscoroutine(result):
        return result
    if awaitable:
        return result
    return _drive(result)


def _drive(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    coro.close()
    raise RuntimeError("async target called from a running event loop; use run_suite_async() or EvalSuite.run_async()")


async def _execute_async(case: EvalCase) -> CaseResult:
    started = time.perf_counter()
    before = len(_calls(case.recorder) or ())
    try:
        output = _invoke(case, awaitable=True)
        if inspect.iscoroutine(output):
            output = await output
        error = None
    except Exception as exc:  # noqa: BLE001 - a target failure is a failed case, not a crashed suite
        output = None
        error = f"{type(exc).__name__}: {exc}"
    return _finish_with(case, output, error, started, before)


def _finish(case: EvalCase) -> CaseResult:
    started = time.perf_counter()
    before = len(_calls(case.recorder) or ())
    try:
        output = _invoke(case, awaitable=False)
        error = None
    except Exception as exc:  # noqa: BLE001 - a target failure is a failed case, not a crashed suite
        output = None
        error = f"{type(exc).__name__}: {exc}"
    return _finish_with(case, output, error, started, before)


def _finish_with(case: EvalCase, output: Any, error: str | None, started: float, before: int) -> CaseResult:
    latency = round((time.perf_counter() - started) * 1000, 3)
    captured = _captured_since(case.recorder, before)
    if captured is None and type(output).__name__ == "CapturedCall":
        captured = output
    view = build_view(output, captured, latency, case.metadata)
    obs = Observation(case, output, captured, error, view.latency_ms, view)
    if error:
        checks = (CheckResult("target", False, error),)
        status = "failed"
    else:
        checks = tuple(_run_check(check, obs) for check in case.checks)
        status = "passed" if all(check.passed for check in checks) else "failed"
    return CaseResult(
        id=case.id, name=case.name, status=status, checks=checks, error=error, latency_ms=view.latency_ms,
        cost_usd=view.cost_usd, tokens=view.tokens, tags=tuple(case.tags), description=case.description,
        metadata=dict(case.metadata),
    )


def _run_check(check: Any, obs: Observation) -> CheckResult:
    if not hasattr(check, "run"):
        if callable(check):
            check = CustomCheck(check)
        else:
            return CheckResult("check", False, f"not a check: {type(check).__name__}")
    name = getattr(check, "name", None) or type(check).__name__
    try:
        result = check.run(obs)
    except Exception as exc:  # noqa: BLE001 - a check bug fails that check
        return CheckResult(name, False, f"{type(exc).__name__}: {exc}")
    if isinstance(result, CheckResult):
        return result
    return verdict(result, name)


def _skipped(case: EvalCase) -> CaseResult:
    return CaseResult(
        id=case.id, name=case.name, status="skipped",
        checks=(CheckResult("skipped", False, "skipped: fail-fast"),),
        error="skipped: fail-fast", tags=tuple(case.tags), description=case.description,
        metadata=dict(case.metadata),
    )
