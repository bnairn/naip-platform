"""Suite runner: sync and async targets, failures, tags, reports, pytest assert_passed()."""

import asyncio
import json
import time

import pytest

from naip.evals import Contains, EvalCase, EvalSuite, MaxCostUsd, SuiteReport, run_suite, run_suite_async


def test_sync_and_async_targets_and_the_readme_gate():
    def upper(text):
        return {"text": text.upper(), "cost_usd": 0.0, "usage": {"input_tokens": 4, "output_tokens": 1}}

    async def lower(text):
        return {"text": text.lower(), "cost_usd": 0.0, "usage": {"input_tokens": 4, "output_tokens": 1}}

    report = EvalSuite([
        EvalCase("upper", input="Hi", target=upper, checks=[Contains("HI"), MaxCostUsd(0.01)]),
        EvalCase("lower", input="Hi", target=lower, tags=["async"], checks=[Contains("hi")]),
    ]).run()
    report.assert_passed()
    assert report.passed_count == 2 and report.cost_usd == 0.0

    again = asyncio.run(run_suite_async([
        EvalCase("lower", input="Hi", target=lower, checks=[Contains("hi")]),
    ]))
    again.assert_passed()


def test_async_target_from_a_running_loop_fails_the_case_not_the_suite():
    async def target():
        return "x"

    async def outer():
        return run_suite([EvalCase("a", target=target, checks=[Contains("x")])])

    report = asyncio.run(outer())
    assert not report.passed
    assert "run_suite_async" in report.cases[0].error


def test_target_exception_is_a_failed_case_and_later_cases_still_run():
    def boom(_):
        raise RuntimeError("provider down")

    report = run_suite([
        EvalCase("boom", input=1, target=boom, checks=[Contains("x")]),
        EvalCase("ok", target=lambda: "yes", checks=[Contains("yes")]),
    ])
    assert report.cases[0].status == "failed" and "RuntimeError: provider down" in report.cases[0].error
    assert report.cases[1].passed
    assert report.passed is False


def test_check_exception_fails_that_check_only():
    class Boom:
        name = "boom"

        def run(self, _obs):
            raise RuntimeError("bad check")

    report = run_suite([
        EvalCase("bad", target=lambda: "ok", checks=[Boom(), Contains("ok")]),
        EvalCase("good", target=lambda: "ok", checks=[Contains("ok")]),
    ])
    assert report.cases[0].status == "failed"
    assert any("RuntimeError" in check.message for check in report.cases[0].checks)
    assert report.cases[1].passed


def test_fail_fast_skips_the_rest_without_calling_them():
    seen = []

    def track(text):
        seen.append(text)
        return text

    report = run_suite([
        EvalCase("a", input="no", target=track, checks=[Contains("yes")]),
        EvalCase("b", input="yes", target=track, checks=[Contains("yes")]),
    ], fail_fast=True)
    assert seen == ["no"]
    assert [case.status for case in report.cases] == ["failed", "skipped"]
    assert report.passed is False
    assert "fail-fast" in report.to_markdown()


def test_tag_filter_is_any_match_and_an_empty_selection_fails_closed():
    cases = [
        EvalCase("cache", target=lambda: "ok", tags=["cache"], checks=[Contains("ok")]),
        EvalCase("privacy", target=lambda: "no", tags=["privacy", "routing"], checks=[Contains("yes")]),
        EvalCase("other", target=lambda: "ok", tags=["output"], checks=[Contains("ok")]),
    ]
    report = run_suite(cases, tags=["privacy", "cache"])
    assert [case.id for case in report.cases] == ["cache", "privacy"]
    assert report.passed is False
    assert run_suite(cases, tags="output").passed
    empty = run_suite(cases, tags=["missing"])
    assert empty.passed is False and empty.cases == ()
    assert "empty suite" in empty.to_markdown()
    assert EvalSuite([]).run().passed is False


def test_recorded_response_or_target_not_both_and_a_case_with_no_checks_passes():
    report = run_suite([
        EvalCase("both", target=lambda: "x", response="x", checks=[Contains("x")]),
        EvalCase("neither", checks=[Contains("x")]),
        EvalCase("ran", target=lambda: "ok"),
    ])
    assert "not both" in report.cases[0].error
    assert "target or a recorded response" in report.cases[1].error
    assert report.cases[2].passed


def test_bad_id_is_rejected_up_front():
    with pytest.raises(ValueError):
        EvalCase("  ")


def test_report_json_and_markdown_omit_prompt_text():
    secret = "super-secret-prompt-token"
    payload = {"system": [{"type": "text", "text": secret, "cache_control": {"type": "ephemeral"}}]}

    def send(_payload):
        time.sleep(0.01)
        return {"text": "ok", "model": "claude-haiku-4-5", "cost_usd": 0.002,
                "usage": {"input_tokens": 3, "output_tokens": 1, "cache_read_input_tokens": 8}}

    report = run_suite([
        EvalCase("cache", input=payload, target=send, description="prompt cache stays",
                 checks=[Contains("ok"), MaxCostUsd(0.01)]),
        EvalCase("miss", target=lambda: "no", checks=[Contains("yes")]),
    ])
    data = json.loads(report.to_json())
    assert data["passed"] is False and data["passed_count"] == 1 and data["failed_count"] == 1
    assert data["cases"][0]["tokens"]["cache_read_tokens"] == 8
    assert data["cases"][0]["description"] == "prompt cache stays"
    assert secret not in report.to_json()
    assert report.cases[0].latency_ms >= 5
    markdown = report.to_markdown()
    assert "# eval suite: failed" in markdown and "| miss | failed |" in markdown
    assert secret not in markdown
    assert isinstance(report, SuiteReport)
    with pytest.raises(AssertionError) as exc:
        report.assert_passed()
    assert "miss" in str(exc.value) and "contains" in str(exc.value)
