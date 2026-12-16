"""Errors raised by naip-embeddings. Messages never contain input text."""

from __future__ import annotations


class EmbeddingError(RuntimeError):
    """The provider's response can't be used (for example, fewer vectors than inputs)."""


class ProviderError(EmbeddingError):
    """The provider rejected a request (after the SDK's own retries).

    The SDK's exception is on ``original`` but not chained (``__cause__``/``__context__`` are suppressed): its
    message can echo the input, and a chained exception would put that text on the app's spans and logs.
    ``error_type`` is its class name and ``status_code`` its HTTP status, when it has one.
    """

    def __init__(self, message: str, *, original: BaseException, position: int) -> None:
        super().__init__(message)
        self.original = original
        self.error_type = type(original).__name__
        status = getattr(original, "status_code", None)
        self.status_code: int | None = status if isinstance(status, int) else None
        self.position = position
