"""Turn any provider's usage object into one shape, and compute cost from it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from naip.cost.pricing import price_for

log = logging.getLogger("naip.cost")
_warned: set[str] = set()


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0          # uncached input (Anthropic reports cache reads/writes separately)
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_5m_tokens: int = 0
    cache_write_1h_tokens: int = 0

    @property
    def total_input(self) -> int:
        return self.input_tokens + self.cache_read_tokens + self.cache_write_5m_tokens + self.cache_write_1h_tokens


def _get(obj: Any, name: str) -> Any:
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def normalize_usage(usage: Any) -> Usage:
    """Anthropic (incl. cache_creation 5m/1h split), OpenAI (prompt/completion, cached_tokens) or a dict."""
    if usage is None:
        return Usage()
    if isinstance(usage, Usage):
        return usage
    inp = _int(_get(usage, "input_tokens"))
    out = _int(_get(usage, "output_tokens"))
    read = _int(_get(usage, "cache_read_input_tokens"))
    w5 = w1 = 0
    creation = _get(usage, "cache_creation")
    if creation is not None and (_get(creation, "ephemeral_5m_input_tokens") is not None
                                 or _get(creation, "ephemeral_1h_input_tokens") is not None):
        w5, w1 = _int(_get(creation, "ephemeral_5m_input_tokens")), _int(_get(creation, "ephemeral_1h_input_tokens"))
    else:
        w5 = _int(_get(usage, "cache_creation_input_tokens"))
    if not inp and not out:  # OpenAI shape
        prompt, out = _int(_get(usage, "prompt_tokens")), _int(_get(usage, "completion_tokens"))
        details = _get(usage, "prompt_tokens_details")
        cached = _int(_get(details, "cached_tokens")) if details is not None else 0
        inp, read = max(prompt - cached, 0), read or cached
    return Usage(inp, out, read, w5, w1)


def compute_cost(model: str, usage: Any = None, **tokens: int) -> float:
    """USD for one call. Pass a usage object or tokens (input_tokens=, output_tokens=, cache_read_tokens=, ...).

    Unknown model: 0.0 and one warning per model, never an exception.
    """
    u = normalize_usage(usage) if usage is not None else Usage(**{k: _int(v) for k, v in tokens.items()})
    p = price_for(model)
    if p is None:
        if model not in _warned:
            _warned.add(model)
            log.warning("naip.cost: no price for model %r; cost recorded as 0", model)
        return 0.0
    p = p.for_prompt(u.total_input)
    total = (u.input_tokens * p.input + u.output_tokens * p.output + u.cache_read_tokens * p.read
             + u.cache_write_5m_tokens * p.write_5m + u.cache_write_1h_tokens * p.write_1h)
    return round(total / 1_000_000, 8)
