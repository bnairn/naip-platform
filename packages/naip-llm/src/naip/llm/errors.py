"""Errors naip-llm raises. Each is recorded on the LLM span before it propagates."""

from __future__ import annotations


class LLMError(RuntimeError):
    """Base class: the call did not produce a usable answer."""

    def __init__(self, message: str, *, model: str | None = None, purpose: str | None = None) -> None:
        super().__init__(message)
        self.model, self.purpose = model, purpose


class TruncatedResponse(LLMError):
    """The answer hit max_tokens. Raise max_tokens or split the work; never parse a cut-off answer."""


class Refused(LLMError):
    """Every model in the chain declined (stop_reason refusal / content_filter)."""


class InvalidOutput(LLMError):
    """Structured output failed validation, even after one retry."""


class ModelUnavailable(LLMError):
    """Every model in the chain failed with a retryable error (rate limit, overload, network) after SDK retries."""
