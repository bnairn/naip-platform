"""One way to read settings for the naip packages and the apps.

    from naip.config import env_int, require, redacted, names

    require(names.NEO4J_URI, names.NEO4J_PASSWORD)      # one ConfigError listing every missing variable
    timeout = env_int(names.NAIP_LLM_TIMEOUT, 600)

The core is standard library only. Pydantic-settings classes for apps are in ``naip.config.settings``
(install ``naip-config[settings]``). This package never fetches secrets: they arrive as environment
variables.
"""

from __future__ import annotations

from naip.config import names
from naip.config._env import (
    MASK,
    SECRET_SUFFIXES,
    ConfigError,
    env_bool,
    env_float,
    env_int,
    env_list,
    env_str,
    in_cloud,
    is_secret,
    redacted,
    require,
)

__version__ = "0.1.0"

__all__ = ["MASK", "SECRET_SUFFIXES", "ConfigError", "env_bool", "env_float", "env_int", "env_list", "env_str",
           "in_cloud", "is_secret", "names", "redacted", "require"]
