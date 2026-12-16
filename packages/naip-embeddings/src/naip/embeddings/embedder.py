"""Embedder: the one way apps embed text.

    emb = Embedder.from_env()                    # NAIP_EMBED_PROVIDER / _MODEL / _DIMENSIONS / _BASE_URL / _CACHE
    res = emb.embed(texts, skip_failures=True)   # res.vectors aligned with texts; None where an input failed
    qvec = emb.embed_query("what did we decide about pricing?")

Order of work in ``embed()``: prepare each text (blank becomes ``" "``, cut to ``max_tokens``), look every key up
in the cache, send only the misses (each distinct text once) in batches under the provider's input and token
limits, in input order, and write the new vectors to the cache after each request.

Each provider request is one naip-obs ``llm()`` span, so it emits one ``llm`` event (``tokens_out=0``, cost
from naip-cost). Input text is never attached to a span, an event or a log line, whatever
``NAIP_CAPTURE_PAYLOADS`` says, and neither are vectors or the provider's error message (which can echo the
input). Failures are logged by exception type and input position.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from naip import obs
from naip.config import env_int, env_str
from naip.cost import compute_cost, price_for
from naip.embeddings import _truncate
from naip.embeddings.cache import Cache, MemoryCache, cache_key, from_spec
from naip.embeddings.errors import EmbeddingError, ProviderError
from naip.embeddings.providers import FakeProvider, OpenAIProvider, Provider, ProviderResponse, VoyageProvider

_log = logging.getLogger("naip.embeddings")

InputType = Literal["document", "query"]


@dataclass(frozen=True)
class EmbedUsage:
    provider: str            # "openai" | "voyage" | "fake"
    model: str
    input_tokens: int
    cost_usd: float | None   # None when naip-cost has no price for the model
    inputs: int              # inputs sent in this request (cache hits excluded)


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float] | None]  # aligned with the input; None only with skip_failures=True
    input_tokens: int                  # sum over requests actually sent
    cost_usd: float | None             # None when a request had no price
    cache_hits: int                    # inputs served from the cache


class _ProviderFailure(Exception):
    """Carries a provider exception out of the span without its message (which can echo the input)."""

    original: BaseException


_failure_types: dict[str, type[_ProviderFailure]] = {}


def _failure(exc: BaseException, provider: str) -> _ProviderFailure:
    # A subclass named after the original exception, so the llm event's error_type stays e.g. "RateLimitError"
    # while the span records only this message.
    name = type(exc).__name__
    cls = _failure_types.get(name)
    if cls is None:
        cls = _failure_types[name] = type(name, (_ProviderFailure,), {})
    f = cls(f"{name} from the {provider} embeddings API")
    f.original = exc
    return f


@dataclass
class _Item:
    key: str
    text: str
    tokens: int
    positions: list[int]


class Embedder:
    def __init__(self, provider: Provider, model: str, *, dimensions: int | None = None, cache: Cache | None = None,
                 max_tokens: int | None = None, batch_size: int | None = None, purpose: str = "embedding",
                 ledger: Any = None, budget: Any = None,
                 on_usage: Callable[[EmbedUsage], None] | None = None) -> None:
        if not model:
            raise ValueError("model is required")
        self.provider, self.model, self.dimensions = provider, model, dimensions
        self.cache: Cache = cache if cache is not None else MemoryCache(maxsize=10_000)
        self.max_tokens = max_tokens if max_tokens is not None else _truncate.default_max_tokens(model)
        limit = provider.max_batch_inputs
        self.batch_size = max(1, min(batch_size, limit) if batch_size is not None else limit)
        self.purpose, self.ledger, self.budget, self.on_usage = purpose, ledger, budget, on_usage

    def __repr__(self) -> str:
        return f"Embedder(provider={self.provider.cache_id!r}, model={self.model!r}, dimensions={self.dimensions!r})"

    @classmethod
    def from_env(cls, **overrides: Any) -> Embedder:
        """NAIP_EMBED_PROVIDER (openai|voyage, default openai), NAIP_EMBED_MODEL (default text-embedding-3-small
        for openai, voyage-3.5 for voyage), NAIP_EMBED_DIMENSIONS (unset), NAIP_EMBED_BASE_URL (openai only),
        NAIP_EMBED_CACHE (memory|none|sqlite:<path>, default memory). Keys: OPENAI_API_KEY, VOYAGE_API_KEY.

        Overrides: ``provider`` (a name or a Provider), ``model``, ``dimensions``, ``base_url``, ``api_key``,
        ``client`` (an SDK client), ``cache`` (a Cache), ``max_retries``, ``timeout``, and any other
        ``Embedder`` argument.
        """
        provider = overrides.pop("provider", None)
        base_url = overrides.pop("base_url", None) or env_str("NAIP_EMBED_BASE_URL")
        api_key = overrides.pop("api_key", None)
        sdk = {k: overrides.pop(k) for k in ("client", "max_retries", "timeout") if k in overrides}
        if provider is None or isinstance(provider, str):
            name = (provider or env_str("NAIP_EMBED_PROVIDER", "openai")).lower()
            if name == "openai":
                provider = OpenAIProvider(api_key=api_key or env_str("OPENAI_API_KEY"), base_url=base_url, **sdk)
            elif name == "voyage":
                provider = VoyageProvider(api_key=api_key or env_str("VOYAGE_API_KEY"), **sdk)
            elif name == "fake":
                provider = FakeProvider()
            else:
                raise ValueError(f"NAIP_EMBED_PROVIDER={name!r}: expected openai or voyage")
        default_model = "voyage-3.5" if provider.name == "voyage" else "text-embedding-3-small"
        model = overrides.pop("model", None) or env_str("NAIP_EMBED_MODEL") or default_model
        if "dimensions" not in overrides:
            overrides["dimensions"] = env_int("NAIP_EMBED_DIMENSIONS")
        if overrides.get("cache") is None:
            overrides["cache"] = from_spec(env_str("NAIP_EMBED_CACHE", "memory"))
        return cls(provider, model, **overrides)

    # ------------------------------------------------------------------ public
    def embed(self, texts: Sequence[str], *, skip_failures: bool = False,
              input_type: InputType | None = None) -> EmbedResult:
        if isinstance(texts, str):
            raise TypeError("embed() takes a sequence of strings; use embed_query() for one text")
        vectors: list[list[float] | None] = [None] * len(texts)
        keyed_type = input_type if self.provider.uses_input_type else None
        items: dict[str, _Item] = {}
        for pos, text in enumerate(texts):
            sent, tokens = _truncate.prepare(text, self.model, self.max_tokens)
            key = cache_key(self.provider.cache_id, self.model, self.dimensions, keyed_type, sent)
            if key in items:
                items[key].positions.append(pos)
            else:
                items[key] = _Item(key, sent, tokens, [pos])

        hits = self.cache.get_many(list(items)) if items else {}
        cache_hits = 0
        for key, vec in hits.items():
            for pos in items[key].positions:
                vectors[pos] = list(vec)
                cache_hits += 1
        misses = [item for key, item in items.items() if key not in hits]

        tokens_total, cost_total, priced = 0, 0.0, True
        for batch in self._batches(misses):
            for item, vec, usage in self._send(batch, input_type, skip_failures):
                if usage is not None:
                    tokens_total += usage.input_tokens
                    if usage.cost_usd is None:
                        priced = False
                    else:
                        cost_total += usage.cost_usd
                if vec is not None:
                    for pos in item.positions:
                        vectors[pos] = list(vec)
        return EmbedResult(vectors, tokens_total, round(cost_total, 8) if priced else None, cache_hits)

    def embed_query(self, text: str) -> list[float]:
        """One query vector (``input_type="query"``). Raises on failure."""
        vec = self.embed([text], input_type="query").vectors[0]
        if vec is None:  # pragma: no cover - only skip_failures produces None
            raise EmbeddingError("no vector returned")
        return vec

    # ------------------------------------------------------------------ internals
    def _batches(self, items: list[_Item]) -> list[list[_Item]]:
        batches: list[list[_Item]] = []
        current: list[_Item] = []
        tokens = 0
        for item in items:
            if current and (len(current) >= self.batch_size
                            or tokens + item.tokens > self.provider.max_batch_tokens):
                batches.append(current)
                current, tokens = [], 0
            current.append(item)
            tokens += item.tokens
        if current:
            batches.append(current)
        return batches

    def _send(self, batch: list[_Item], input_type: str | None,
              skip_failures: bool) -> list[tuple[_Item, list[float] | None, EmbedUsage | None]]:
        """Vectors for one batch. Usage is attached to the first item of each request that succeeded."""
        try:
            resp, usage = self._request(batch, input_type)
        except _ProviderFailure as f:
            if not skip_failures:
                name, first = type(f.original).__name__, batch[0].positions[0]
                _log.warning("naip-embeddings: %s on a request of %d inputs (first position %d)",
                             name, len(batch), first)
                raise ProviderError(f"{name} from the {self.provider.name} embeddings API on a request of "
                                    f"{len(batch)} inputs (first position {first})",
                                    original=f.original, position=first) from None
            if len(batch) == 1:
                _log.warning("naip-embeddings: %s at position %d; skipped", type(f.original).__name__,
                             batch[0].positions[0])
                return [(batch[0], None, None)]
            _log.warning("naip-embeddings: %s on a request of %d inputs; retrying one at a time",
                         type(f.original).__name__, len(batch))
            out: list[tuple[_Item, list[float] | None, EmbedUsage | None]] = []
            for item in batch:
                out.extend(self._send([item], input_type, skip_failures))
            return out
        self.cache.put_many({item.key: vec for item, vec in zip(batch, resp.vectors, strict=True)})
        return [(item, vec, usage if i == 0 else None)
                for i, (item, vec) in enumerate(zip(batch, resp.vectors, strict=True))]

    def _request(self, batch: list[_Item], input_type: str | None) -> tuple[ProviderResponse, EmbedUsage]:
        if self.budget is not None:
            self.budget.check()       # raises naip.cost.BudgetExceeded at the hard cap, before sending
        texts = [item.text for item in batch]
        with obs.llm(self.model, self.purpose, backend=self.provider.name, inputs=len(batch),
                     input_type=input_type, dimensions=self.dimensions) as span:
            try:
                resp = self.provider.embed(texts, self.model, dimensions=self.dimensions, input_type=input_type)
            except Exception as e:  # noqa: BLE001 - any SDK error; re-raised without its message
                raise _failure(e, self.provider.name) from None
            if len(resp.vectors) != len(batch):
                raise EmbeddingError(f"the {self.provider.name} embeddings API returned {len(resp.vectors)} "
                                     f"vectors for {len(batch)} inputs")
            cost = compute_cost(self.model, input_tokens=resp.input_tokens) if price_for(self.model) else None
            raw_usage = {"input_tokens": resp.input_tokens, "output_tokens": 0}
            span.record_usage(raw_usage, self.model, cost_usd=cost)
        usage = EmbedUsage(self.provider.name, self.model, resp.input_tokens, cost, len(batch))
        self._record_spend(raw_usage, cost)
        if self.on_usage is not None:
            try:
                self.on_usage(usage)
            except Exception:  # noqa: BLE001 - an accounting hook must never break the call
                _log.warning("naip-embeddings: on_usage hook failed", exc_info=True)
        return resp, usage

    def _record_spend(self, raw_usage: dict, cost: float | None) -> None:
        if self.ledger is None:
            return
        try:
            self.ledger.record(self.model, raw_usage, feature=self.purpose, run_id=obs.current_trace_id(),
                               cost_usd=cost)
        except Exception:  # noqa: BLE001 - spend accounting must never break the call
            _log.warning("naip-embeddings: ledger.record failed", exc_info=True)
