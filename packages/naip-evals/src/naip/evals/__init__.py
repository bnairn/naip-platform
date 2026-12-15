"""naip-evals: regression and policy checks for CI. No network, no API spend unless an app passes a judge.

    from naip.evals import EvalCase, EvalSuite, Contains, HasCacheControl, MaxCostUsd

    report = EvalSuite([
        EvalCase("cache", input=payload, target=send, checks=[HasCacheControl(cache_type="ephemeral")]),
        EvalCase("budget", input=payload, target=send, checks=[MaxCostUsd(0.05), Contains("ok")]),
    ]).run()
    report.assert_passed()          # AssertionError carries a markdown report; pytest goes red
"""

from naip.evals.checks import (
    CacheControlPreserved,
    Contains,
    CustomCheck,
    HasCacheControl,
    HasCacheHit,
    LLMJudgeCheck,
    MatchesRegex,
    MaxCostUsd,
    MaxLatencyMs,
    MaxTokens,
    ModelAllowed,
    ModelForbidden,
    NoPayloadLeakage,
    NotContains,
    ToolCalled,
    ToolNotCalled,
    ValidJson,
)
from naip.evals.model import (
    CallView,
    CaseResult,
    Check,
    CheckResult,
    EvalCase,
    Observation,
    SuiteReport,
    TokenTotals,
    ToolCall,
)
from naip.evals.record import CapturedCall, Recording, RecordingBackend, RecordingClient
from naip.evals.runner import EvalSuite, run_suite, run_suite_async

__all__ = ["CacheControlPreserved", "CallView", "CapturedCall", "CaseResult", "Check", "CheckResult", "Contains",
           "CustomCheck", "EvalCase", "EvalSuite", "HasCacheControl", "HasCacheHit", "LLMJudgeCheck", "MatchesRegex",
           "MaxCostUsd", "MaxLatencyMs", "MaxTokens", "ModelAllowed", "ModelForbidden", "NoPayloadLeakage",
           "NotContains", "Observation", "Recording", "RecordingBackend", "RecordingClient", "SuiteReport",
           "TokenTotals", "ToolCall", "ToolCalled", "ToolNotCalled", "ValidJson", "run_suite", "run_suite_async"]
__version__ = "0.1.1"
