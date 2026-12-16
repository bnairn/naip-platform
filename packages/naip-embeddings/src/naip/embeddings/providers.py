"""Embedding providers: OpenAI (and compatible endpoints), Voyage, and a fake for tests.

The SDKs are optional extras and are imported only when a provider builds its client, so the core install
(and the test suite) needs neither. Pass ``client=`` to use an SDK client you already have.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ProviderResponse:
    vectors: list[list[float]]   # one per input, in input order
    input_tokens: int


@runtime_checkable
class Provider(Protocol):
    name: str
    cache_id: str            # name plus endpoint, e.g. "openai:llm.example.internal"; first field of the cache key
    uses_input_type: bool    # False: the API ignores input_type, and the cache key holds null for it
    max_batch_inputs: int
    max_batch_tokens: int

    def embed(self, texts: list[str], model: str, *, dimensions: int | None,
              input_type: str | None) -> ProviderResponse: ...


def openai_cache_id(base_url: str | None) -> str:
    """``openai`` for OpenAI's own API, ``openai:<host[:port]>`` for a compatible endpoint."""
    if not base_url:
        return "openai"
    parts = urlsplit(base_url if "//" in base_url else f"//{base_url}")
    host = (parts.hostname or base_url).lower()
    if host == "api.openai.com":
        return "openai"
    return f"openai:{host}:{parts.port}" if parts.port else f"openai:{host}"


class OpenAIProvider:
    """OpenAI's embeddings API or any OpenAI-compatible endpoint (``base_url``). Extra ``openai``.

    Retries (429, 5xx, connection, timeout) are the SDK's own: ``max_retries`` is passed through.
    """

    name = "openai"
    uses_input_type = False

    def __init__(self, *, api_key: str | None = None, base_url: str | None = None, max_retries: int = 2,
                 timeout: float = 60.0, client: Any = None, max_batch_inputs: int = 2048,
                 max_batch_tokens: int = 300_000) -> None:
        self.base_url, self.max_retries, self.timeout = base_url, max_retries, timeout
        self.cache_id = openai_cache_id(base_url)
        self.max_batch_inputs, self.max_batch_tokens = max_batch_inputs, max_batch_tokens
        self._api_key = api_key
        self._client = client

    def __repr__(self) -> str:
        return f"OpenAIProvider(cache_id={self.cache_id!r})"

    @property
    def client(self) -> Any:
        if self._client is None:
            import openai

            self._client = openai.OpenAI(api_key=self._api_key, base_url=self.base_url,
                                         max_retries=self.max_retries, timeout=self.timeout)
        return self._client

    def embed(self, texts: list[str], model: str, *, dimensions: int | None,
              input_type: str | None) -> ProviderResponse:
        kwargs: dict[str, Any] = {"model": model, "input": texts}
        if dimensions is not None:
            kwargs["dimensions"] = dimensions
        resp = self.client.embeddings.create(**kwargs)
        data = sorted(resp.data, key=lambda d: getattr(d, "index", 0))
        usage = getattr(resp, "usage", None)
        return ProviderResponse([list(d.embedding) for d in data], int(getattr(usage, "prompt_tokens", 0) or 0))


class VoyageProvider:
    """Voyage AI. Extra ``voyage``. ``input_type`` ("query"/"document") changes the vector, so it is keyed."""

    name = "voyage"
    cache_id = "voyage"
    uses_input_type = True

    # 1,000 inputs per request; 120,000 tokens is the lowest of Voyage's per-model request limits.
    def __init__(self, *, api_key: str | None = None, max_retries: int = 2, timeout: float | None = 60.0,
                 client: Any = None, max_batch_inputs: int = 1000, max_batch_tokens: int = 120_000) -> None:
        self.max_retries, self.timeout = max_retries, timeout
        self.max_batch_inputs, self.max_batch_tokens = max_batch_inputs, max_batch_tokens
        self._api_key = api_key
        self._client = client

    def __repr__(self) -> str:
        return "VoyageProvider()"

    @property
    def client(self) -> Any:
        if self._client is None:
            import voyageai

            self._client = voyageai.Client(api_key=self._api_key, max_retries=self.max_retries,
                                           timeout=self.timeout)
        return self._client

    def embed(self, texts: list[str], model: str, *, dimensions: int | None,
              input_type: str | None) -> ProviderResponse:
        kwargs: dict[str, Any] = {"model": model, "input_type": input_type}
        if dimensions is not None:
            kwargs["output_dimension"] = dimensions
        resp = self.client.embed(texts, **kwargs)
        return ProviderResponse([list(v) for v in resp.embeddings], int(getattr(resp, "total_tokens", 0) or 0))


class FakeProviderError(RuntimeError):
    """What FakeProvider raises for a rejected input (the message never includes the text)."""


@dataclass
class FakeProvider:
    """Deterministic vectors from a hash of the text. Records every request; can reject chosen inputs.

    ``fail_on``: texts that make any request containing them fail. ``drop_vectors``: return that many fewer
    vectors than inputs (to test misalignment). Tokens are one per whitespace-separated word (at least 1).
    """

    dimensions: int = 8
    fail_on: Collection[str] = ()
    uses_input_type: bool = False
    cache_id: str = "fake"
    max_batch_inputs: int = 2048
    max_batch_tokens: int = 300_000
    drop_vectors: int = 0
    name: str = "fake"
    requests: list[dict[str, Any]] = field(default_factory=list)

    def vector(self, text: str, model: str, dimensions: int | None = None, input_type: str | None = None) -> list[float]:
        n = dimensions or self.dimensions
        seed = f"{model}|{input_type if self.uses_input_type else ''}|{text}".encode()
        out: list[float] = []
        counter = 0
        while len(out) < n:
            digest = hashlib.sha256(seed + counter.to_bytes(4, "big")).digest()
            out.extend(v / 2**32 for v in struct.unpack(">8I", digest))
            counter += 1
        return out[:n]

    def embed(self, texts: list[str], model: str, *, dimensions: int | None,
              input_type: str | None) -> ProviderResponse:
        self.requests.append({"texts": list(texts), "model": model, "dimensions": dimensions,
                              "input_type": input_type})
        if any(t in self.fail_on for t in texts):
            raise FakeProviderError("the fake provider rejected an input")
        vectors = [self.vector(t, model, dimensions, input_type) for t in texts]
        if self.drop_vectors:
            vectors = vectors[:max(0, len(vectors) - self.drop_vectors)]
        return ProviderResponse(vectors, sum(max(1, len(t.split())) for t in texts))
