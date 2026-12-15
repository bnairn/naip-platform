"""Pydantic-settings classes for apps. Needs the extra: ``naip-config[settings]``.

    from naip.config.settings import BaseAppSettings, Neo4jConfig, settings_for

    class Settings(BaseAppSettings, Neo4jConfig):
        max_iterations: int = 6          # app-specific fields only

    get_settings = settings_for(Settings)

Fields read the upper-cased environment variable of the same name (``neo4j_uri`` reads ``NEO4J_URI``),
then a ``.env`` file in the working directory if there is one. A missing required field raises the same
``ConfigError`` as ``naip.config.require``, listing every missing variable. ``repr()`` masks the value of
every secret-looking field (``*_password``, ``*_key``, ...); use ``redacted(settings.model_dump())`` to log
the whole config.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

try:
    from pydantic import ValidationError
    from pydantic_settings import BaseSettings, SettingsConfigDict
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise ImportError("naip.config.settings needs pydantic-settings: install naip-config[settings]") from exc

from naip.config._env import MASK, ConfigError, is_secret, missing_message

S = TypeVar("S", bound=BaseSettings)


def _variable(cls: type[BaseSettings], loc: tuple[Any, ...]) -> str:
    field = str(loc[0]) if loc else "?"
    return (str(cls.model_config.get("env_prefix") or "") + field).upper()


def _config_error(cls: type[BaseSettings], exc: ValidationError) -> ConfigError:
    missing: list[str] = []
    invalid: list[str] = []
    for error in exc.errors():
        name = _variable(cls, tuple(error.get("loc") or ()))
        if error.get("type") == "missing":
            missing.append(name)
        else:
            invalid.append(f"{name}: {error.get('msg')}")
    parts = ([missing_message(missing)] if missing else []) + invalid
    return ConfigError(f"{cls.__name__}: " + "; ".join(parts), missing=missing)


class NaipSettings(BaseSettings):
    """Shared base: ``.env`` loading (no file is fine), unknown variables ignored, ``ConfigError`` on failure."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def __init__(self, **values: Any) -> None:
        try:
            super().__init__(**values)
        except ValidationError as exc:
            raise _config_error(type(self), exc) from exc

    def __repr_args__(self) -> Iterator[tuple[str | None, Any]]:
        for key, value in super().__repr_args__():
            yield key, (MASK if key and is_secret(key) and value not in (None, "") else value)


class BaseAppSettings(NaipSettings):
    """What every app has. ``APP_ENV`` (default ``dev``) and ``LOG_LEVEL`` (default ``INFO``)."""

    app_env: str = "dev"
    log_level: str = "INFO"


class Neo4jConfig(NaipSettings):
    """``NEO4J_URI``, ``NEO4J_USERNAME`` and ``NEO4J_PASSWORD`` (required), ``NEO4J_DATABASE`` (default ``neo4j``).

    The password is a plain ``str``, as the apps use it today; ``repr()`` masks it.
    """

    neo4j_uri: str
    neo4j_username: str
    neo4j_password: str
    neo4j_database: str = "neo4j"


def settings_for(cls: type[S]) -> Callable[[], S]:
    """A cached ``get_settings()`` for ``cls``: the same instance on every call until ``cache_clear()``."""

    @functools.lru_cache(maxsize=1)
    def get_settings() -> S:
        return cls()

    get_settings.__doc__ = f"The process-wide {cls.__name__}, read once. ``get_settings.cache_clear()`` in tests."
    return get_settings


__all__ = ["BaseAppSettings", "ConfigError", "NaipSettings", "Neo4jConfig", "settings_for"]
