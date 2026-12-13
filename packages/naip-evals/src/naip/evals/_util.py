"""Small helpers shared inside naip-evals. Not part of the public API."""

from __future__ import annotations

from typing import Any


def get(obj: Any, name: str, default: Any = None) -> Any:
    """Dict key or attribute. ``None`` objects return ``default``."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def jsonable(value: Any, depth: int = 0) -> Any:
    """A JSON-safe copy. Unknown objects become their ``str`` so a report always serialises."""
    if depth > 6:
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): jsonable(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v, depth + 1) for v in value]
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return jsonable(dump(), depth + 1)
        except Exception:  # noqa: BLE001 - a judge model must not break the report
            return str(value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            return jsonable(to_dict(), depth + 1)
        except Exception:  # noqa: BLE001
            return str(value)
    return str(value)


def excerpt(text: str, n: int = 80) -> str:
    flat = " ".join(text.split())
    if len(flat) <= n:
        return flat
    return flat[: n - 3] + "..."


def usd(amount: float) -> str:
    rendered = f"{amount:.8f}".rstrip("0").rstrip(".")
    return f"${rendered or '0'}"
