"""The one price table (USD per million tokens). Dated: update here, bump the version, every app follows.

Sources:
- Anthropic: list prices from the claude-api skill (cached 2026-11-03).
- OpenAI chat: re-checked 2026-12-16 against OpenRouter's public models API
  (https://openrouter.ai/api/v1/models), which passes through OpenAI's list price; unchanged (issue #57).
- xAI (through OpenRouter as x-ai/...): OpenRouter's public models API, read by Bryan 2026-12-16 (issue #57).
  No cache-write price is listed; OpenAI-style usage reports no cache writes, so none is charged.
- OpenAI embeddings: re-checked 2026-12-16 against OpenRouter's public models API
  (https://openrouter.ai/api/v1/models), which passes through OpenAI's list price; unchanged (issue #76).
- Voyage embeddings: Voyage's pricing page (https://docs.voyageai.com/pricing), read 2026-12-16 (issue #76).
  The free-token allowance on the voyage-4 family is ignored: every model is priced at list.
OpenAI and xAI models have no cache-write charge, and their usage reports none, so the write multipliers never apply.
Embedding models charge for input only (output 0.0) and have no prompt caching.
Cache tiers: reads default to 0.1x input, 5-minute writes to 1.25x input and 1-hour writes to 2x input,
unless a model lists its own cache-read rate (newer models price reads separately).

Long-context tiers: a model may charge more once a prompt is over a token threshold (Haiku 5.5: $0.10/$0.50
up to 100K prompt tokens, $0.50/$2.50 beyond, from the same source). The prompt size is input + cache read +
cache writes, and above the threshold every token of the call is billed at the tier's rates. Cache rates in
the tier use the same multipliers on the tier's input price unless the tier lists its own cache-read rate.
"""

from __future__ import annotations

from dataclasses import dataclass

PRICES_AS_OF = "2026-12-16"


@dataclass(frozen=True)
class LongContextTier:
    threshold: int                    # prompt tokens; the tier applies to prompts strictly over this
    input: float
    output: float
    cache_read: float | None = None   # None: 0.1 x the tier's input


@dataclass(frozen=True)
class ModelPrice:
    input: float
    output: float
    cache_read: float | None = None   # None: 0.1 x input
    note: str = ""
    long_context: LongContextTier | None = None

    def for_prompt(self, prompt_tokens: int) -> ModelPrice:
        """The prices that apply to a call whose prompt (input + cache read + cache writes) is this size."""
        lc = self.long_context
        if lc is None or prompt_tokens <= lc.threshold:
            return self
        return ModelPrice(lc.input, lc.output, lc.cache_read, note=self.note)

    @property
    def read(self) -> float:
        return self.input * 0.1 if self.cache_read is None else self.cache_read

    @property
    def write_5m(self) -> float:
        return self.input * 1.25

    @property
    def write_1h(self) -> float:
        return self.input * 2.0


MODEL_PRICES: dict[str, ModelPrice] = {
    # Anthropic, current generation
    "claude-fable-5-2": ModelPrice(8.00, 40.00, 0.20),
    "claude-fable-5-1": ModelPrice(10.00, 50.00, 0.25),
    "claude-fable-5": ModelPrice(10.00, 50.00),
    "claude-opus-5-5": ModelPrice(4.00, 20.00, 0.20),
    "claude-opus-5": ModelPrice(5.00, 25.00),
    "claude-opus-4-8": ModelPrice(5.00, 25.00),
    "claude-opus-4-7": ModelPrice(5.00, 25.00),
    "claude-opus-4-6": ModelPrice(5.00, 25.00),
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, 0.10),
    "claude-sonnet-5": ModelPrice(2.00, 10.00),
    "claude-sonnet-4-6": ModelPrice(3.00, 15.00),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, note="up to 100K-token prompts ($0.50/$2.50 beyond)",
                                   long_context=LongContextTier(100_000, 0.50, 2.50)),
    "claude-haiku-4-5": ModelPrice(1.00, 5.00),
    # OpenAI chat (direct or through OpenRouter as openai/...): OpenAI's list prices, cached input at 0.5x.
    # Confirmed 2026-12-16 against OpenRouter's models API (openai/gpt-4o, openai/gpt-4o-mini), issue #57.
    "gpt-4o": ModelPrice(2.50, 10.00, 1.25),
    "gpt-4o-mini": ModelPrice(0.15, 0.60, 0.075),
    # xAI through OpenRouter (x-ai/...): OpenRouter's models API, 2026-12-16 (issue #57). Cached input $0.20.
    "grok-4.20": ModelPrice(1.25, 2.50, 0.20),
    # OpenAI embeddings (input only), re-checked 2026-12-16
    "text-embedding-3-small": ModelPrice(0.02, 0.0),
    "text-embedding-3-large": ModelPrice(0.13, 0.0),
    # Voyage embeddings (input only), from Voyage's pricing page 2026-12-16
    "voyage-4-large": ModelPrice(0.12, 0.0),
    "voyage-4": ModelPrice(0.06, 0.0),
    "voyage-4-lite": ModelPrice(0.02, 0.0),
    "voyage-3-large": ModelPrice(0.18, 0.0, note="listed by Voyage as an older model"),
    "voyage-3.5": ModelPrice(0.06, 0.0, note="listed by Voyage as an older model"),
    "voyage-3.5-lite": ModelPrice(0.02, 0.0, note="listed by Voyage as an older model"),
}

# Common aliases / provider-prefixed ids that map to the same price.
ALIASES = {"anthropic/claude-opus-5-5": "claude-opus-5-5", "anthropic/claude-sonnet-5-5": "claude-sonnet-5-5",
           "anthropic/claude-haiku-5-5": "claude-haiku-5-5"}


# OpenRouter-style "<provider>/<model>" ids resolve to the bare id for these providers.
PROVIDER_PREFIXES = ("anthropic/", "openai/", "x-ai/")


def price_for(model: str) -> ModelPrice | None:
    model = ALIASES.get(model, model)
    for prefix in PROVIDER_PREFIXES:
        if model.startswith(prefix):
            model = model[len(prefix):]
            break
    return MODEL_PRICES.get(model)
