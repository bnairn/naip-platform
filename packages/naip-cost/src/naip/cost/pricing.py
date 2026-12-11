"""The one price table (USD per million tokens). Dated: update here, bump the version, every app follows.

Source: Anthropic list prices from the claude-api skill (cached 2026-11-03); OpenAI embedding prices.
Cache tiers: reads default to 0.1x input, 5-minute writes to 1.25x input and 1-hour writes to 2x input,
unless a model lists its own cache-read rate (newer models price reads separately).
"""

from __future__ import annotations

from dataclasses import dataclass

PRICES_AS_OF = "2026-11-03"


@dataclass(frozen=True)
class ModelPrice:
    input: float
    output: float
    cache_read: float | None = None   # None: 0.1 x input
    note: str = ""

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
    "claude-fable-5-1": ModelPrice(10.00, 50.00),
    "claude-fable-5": ModelPrice(10.00, 50.00),
    "claude-opus-5-5": ModelPrice(4.00, 20.00, 0.20),
    "claude-opus-5": ModelPrice(5.00, 25.00),
    "claude-opus-4-8": ModelPrice(5.00, 25.00),
    "claude-opus-4-7": ModelPrice(5.00, 25.00),
    "claude-opus-4-6": ModelPrice(5.00, 25.00),
    "claude-sonnet-5-5": ModelPrice(2.00, 10.00, 0.10),
    "claude-sonnet-5": ModelPrice(2.00, 10.00),
    "claude-sonnet-4-6": ModelPrice(3.00, 15.00),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, note="up to 100K-token prompts ($0.50/$2.50 beyond)"),
    "claude-haiku-4-5": ModelPrice(1.00, 5.00),
    # OpenAI embeddings (input only)
    "text-embedding-3-small": ModelPrice(0.02, 0.0),
    "text-embedding-3-large": ModelPrice(0.13, 0.0),
}

# Common aliases / provider-prefixed ids that map to the same price.
ALIASES = {"anthropic/claude-opus-5-5": "claude-opus-5-5", "anthropic/claude-sonnet-5-5": "claude-sonnet-5-5",
           "anthropic/claude-haiku-5-5": "claude-haiku-5-5"}


def price_for(model: str) -> ModelPrice | None:
    return MODEL_PRICES.get(ALIASES.get(model, model))
