"""Model prices for cost on LLM spans (USD per million tokens). Dated: update when prices change.

Until naip-cost exists this is the single table. Unknown models get no cost (tokens are still recorded).
Cache reads default to 0.1x input and 5-minute cache writes to 1.25x input unless listed.
"""

from __future__ import annotations

PRICES_AS_OF = "2026-11-03"  # Anthropic list prices (claude-api skill table)

# model: (input, output, cache_read or None for 0.1x input)
PRICES: dict[str, tuple[float, float, float | None]] = {
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5-1": (10.00, 50.00, None),
    "claude-fable-5": (10.00, 50.00, None),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, None),
    "claude-opus-4-8": (5.00, 25.00, None),
    "claude-opus-4-7": (5.00, 25.00, None),
    "claude-opus-4-6": (5.00, 25.00, None),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, None),
    "claude-sonnet-4-6": (3.00, 15.00, None),
    "claude-haiku-5-5": (0.10, 0.50, None),
    "claude-haiku-4-5": (1.00, 5.00, None),
}


def cost_usd(model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0,
             cache_write_tokens: int = 0) -> float | None:
    price = PRICES.get(model)
    if price is None:
        return None
    inp, out, read = price
    read = inp * 0.1 if read is None else read
    total = (input_tokens * inp + output_tokens * out + cache_read_tokens * read + cache_write_tokens * inp * 1.25)
    return round(total / 1_000_000, 6)
