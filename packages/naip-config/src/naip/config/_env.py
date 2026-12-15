"""Typed readers for environment variables. Standard library only.

Every reader treats an unset variable and one that is empty (or only whitespace) the same way: it
returns the default. Values are stripped. A value that doesn't parse raises ``ConfigError`` naming the
variable. Each reader takes an optional ``environ`` mapping (default ``os.environ``) for tests.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from typing import Any, TypeVar, overload

T = TypeVar("T")

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

SECRET_SUFFIXES: tuple[str, ...] = ("KEY", "PASSWORD", "SECRET", "TOKEN", "WEBHOOK")
"""A key is secret-looking when it is one of these, or ends in ``_`` plus one of these (any case)."""

_SECRET_RE = re.compile(r"(?:^|_)(?:" + "|".join(SECRET_SUFFIXES) + r")$", re.IGNORECASE)
MASK = "***"


class ConfigError(ValueError):
    """A setting is missing or malformed. ``missing`` lists every missing variable name."""

    def __init__(self, message: str, missing: Iterable[str] = ()) -> None:
        super().__init__(message)
        self.missing: tuple[str, ...] = tuple(missing)


def _raw(name: str, environ: Mapping[str, str] | None) -> str | None:
    value = (os.environ if environ is None else environ).get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


@overload
def env_str(name: str, default: None = None, *, environ: Mapping[str, str] | None = None) -> str | None: ...
@overload
def env_str(name: str, default: str, *, environ: Mapping[str, str] | None = None) -> str: ...
def env_str(name: str, default: str | None = None, *, environ: Mapping[str, str] | None = None) -> str | None:
    """The stripped value of ``name``, or ``default`` when it is unset or empty."""
    value = _raw(name, environ)
    return default if value is None else value


def env_bool(name: str, default: bool = False, *, environ: Mapping[str, str] | None = None) -> bool:
    """``1/true/yes/on`` or ``0/false/no/off`` (any case). Anything else raises ``ConfigError``."""
    value = _raw(name, environ)
    if value is None:
        return default
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name}={value!r}: expected one of 1/true/yes/on or 0/false/no/off")


def _number(name: str, default: T, environ: Mapping[str, str] | None, kind: type, label: str) -> Any:
    value = _raw(name, environ)
    if value is None:
        return default
    try:
        return kind(value)
    except ValueError:
        raise ConfigError(f"{name}={value!r}: expected {label}") from None


@overload
def env_int(name: str, default: None = None, *, environ: Mapping[str, str] | None = None) -> int | None: ...
@overload
def env_int(name: str, default: int, *, environ: Mapping[str, str] | None = None) -> int: ...
def env_int(name: str, default: int | None = None, *, environ: Mapping[str, str] | None = None) -> int | None:
    """An integer, or ``default`` when unset or empty."""
    return _number(name, default, environ, int, "an integer")


@overload
def env_float(name: str, default: None = None, *, environ: Mapping[str, str] | None = None) -> float | None: ...
@overload
def env_float(name: str, default: float, *, environ: Mapping[str, str] | None = None) -> float: ...
def env_float(name: str, default: float | None = None, *, environ: Mapping[str, str] | None = None) -> float | None:
    """A number, or ``default`` when unset or empty."""
    return _number(name, default, environ, float, "a number")


def env_list(name: str, default: Iterable[str] = (), *, environ: Mapping[str, str] | None = None) -> list[str]:
    """A comma-separated list: items stripped, empty items dropped. ``default`` (a copy) when unset or empty."""
    value = _raw(name, environ)
    if value is None:
        return list(default)
    return [item.strip() for item in value.split(",") if item.strip()]


def require(*names: str, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The values of ``names``. Raises one ``ConfigError`` listing every one that is unset or empty."""
    values = {name: _raw(name, environ) for name in names}
    missing = [name for name, value in values.items() if value is None]
    if missing:
        raise ConfigError(missing_message(missing), missing=missing)
    return {name: value for name, value in values.items() if value is not None}


def missing_message(missing: Iterable[str]) -> str:
    names = list(missing)
    noun = "variable" if len(names) == 1 else "variables"
    return f"missing required environment {noun}: {', '.join(names)}"


def is_secret(key: str) -> bool:
    """True for a secret-looking key: ``KEY``, ``PASSWORD``, ``SECRET``, ``TOKEN``, ``WEBHOOK`` or ``*_<that>``."""
    return bool(_SECRET_RE.search(key))


def redacted(mapping: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``mapping`` with the value of every secret-looking key replaced by ``***``.

    For logging the configuration at startup. A secret that is unset (``None`` or ``""``) stays as it is,
    so the log still shows that it is missing.
    """
    return {key: (MASK if is_secret(str(key)) and value not in (None, "") else value) for key, value in mapping.items()}


def in_cloud(*, environ: Mapping[str, str] | None = None) -> bool:
    """True under Cloud Run: a service sets ``K_SERVICE``, a job sets ``CLOUD_RUN_JOB``."""
    return bool(_raw("K_SERVICE", environ) or _raw("CLOUD_RUN_JOB", environ))
