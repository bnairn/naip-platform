"""Cost for LLM spans comes from naip-cost (the one dated price table), when it's installed.

Without naip-cost, spans still record tokens but no cost. naip-obs never keeps its own table, so two tables
can't disagree.
"""

from __future__ import annotations

try:
    from naip.cost import PRICES_AS_OF, compute_cost, normalize_usage, price_for
except ImportError:  # pragma: no cover - exercised only without naip-cost installed
    PRICES_AS_OF = None
    compute_cost = normalize_usage = price_for = None


def available() -> bool:
    return compute_cost is not None


def cost_usd(model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0,
             cache_write_tokens: int = 0) -> float | None:
    """USD for the given tokens, or None if naip-cost isn't installed or the model has no price."""
    if not available() or price_for(model) is None:
        return None
    return compute_cost(model, input_tokens=input_tokens, output_tokens=output_tokens,
                        cache_read_tokens=cache_read_tokens, cache_write_5m_tokens=cache_write_tokens)
