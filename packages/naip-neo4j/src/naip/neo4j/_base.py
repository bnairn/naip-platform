"""What the sync and async clients share: settings, driver defaults, retry rules, counters and spans."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from naip.config import env_str, names, require
from neo4j.exceptions import ServiceUnavailable, SessionExpired, TransientError

try:
    from naip.obs import step as _obs_step
except ImportError:  # pragma: no cover - exercised only without naip-obs installed
    _obs_step = None

log = logging.getLogger("naip.neo4j")

# Aura-safe driver defaults, from the batch ingester (workgraph's db.py). Aura drops pooled connections
# that sit idle; the liveness check makes the driver test a connection idle longer than this before reusing
# it, and the lifetime recycles connections before Aura closes them.
LIVENESS_CHECK_TIMEOUT_S = 30.0
MAX_CONNECTION_LIFETIME_S = 900.0          # 15 min; the driver's default is 3600
CONNECTION_ACQUISITION_TIMEOUT_S = 60.0
MAX_TRANSACTION_RETRY_TIME_S = 30.0        # how long the driver retries a managed transaction

# Deliberately narrow: these mean the connection or cluster member went away, not that the query is wrong.
# A ClientError (bad Cypher, constraint violation) raises at once.
RETRYABLE_ERRORS: tuple[type[Exception], ...] = (SessionExpired, ServiceUnavailable, TransientError)

COUNTER_FIELDS = ("nodes_created", "nodes_deleted", "relationships_created", "relationships_deleted",
                  "properties_set", "labels_added", "labels_removed", "indexes_added", "indexes_removed",
                  "constraints_added", "constraints_removed", "system_updates")

QUERY_CHARS = 200
_STRING_LITERAL_RE = re.compile(r"""'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*\"""")


def retry_delay(attempt: int, base_delay: float, max_delay: float) -> float:
    """Seconds to wait after failed ``attempt`` (1-based): ``base_delay`` doubled each time, capped."""
    return min(max_delay, base_delay * (2 ** (attempt - 1)))


def counters(summary: Any) -> dict[str, int]:
    """The update counters of a ``ResultSummary`` as a plain dict."""
    c = summary.counters
    return {field: int(getattr(c, field, 0) or 0) for field in COUNTER_FIELDS}


def query_shape(cypher: str) -> str:
    """The query for a span: string literals replaced by ``'?'``, whitespace collapsed, truncated.

    Parameter values are never recorded; masking literals keeps inline values out too.
    """
    shape = " ".join(_STRING_LITERAL_RE.sub("'?'", cypher).split())
    return shape if len(shape) <= QUERY_CHARS else shape[:QUERY_CHARS - 1] + "…"


class _NoSpan:
    def set(self, **values: Any) -> None:
        pass


@contextmanager
def span(operation: str, cypher: str, database: str) -> Iterator[Any]:
    """A naip-obs ``step`` span (``neo4j.<operation>``) when naip-obs is installed; otherwise nothing."""
    if _obs_step is None:
        yield _NoSpan()
        return
    with _obs_step(f"neo4j.{operation}", query=query_shape(cypher), database=database) as s:
        yield s


class ClientBase:
    """Settings and driver configuration. Arguments override ``NEO4J_*`` from the environment."""

    def __init__(self, uri: str | None = None, user: str | None = None, password: str | None = None,
                 database: str | None = None, *,
                 liveness_check_timeout: float | None = LIVENESS_CHECK_TIMEOUT_S,
                 max_connection_lifetime: float = MAX_CONNECTION_LIFETIME_S,
                 connection_acquisition_timeout: float = CONNECTION_ACQUISITION_TIMEOUT_S,
                 max_transaction_retry_time: float = MAX_TRANSACTION_RETRY_TIME_S,
                 keep_alive: bool = True,
                 environ: Mapping[str, str] | None = None,
                 **driver_config: Any) -> None:
        given = {names.NEO4J_URI: uri, names.NEO4J_USERNAME: user, names.NEO4J_PASSWORD: password}
        from_env = require(*[name for name, value in given.items() if value is None], environ=environ)
        values = {name: value if value is not None else from_env[name] for name, value in given.items()}
        self.uri: str = values[names.NEO4J_URI]
        self.user: str = values[names.NEO4J_USERNAME]
        self._password: str = values[names.NEO4J_PASSWORD]
        self.database: str = database or env_str(names.NEO4J_DATABASE, "neo4j", environ=environ)
        self.driver_config: dict[str, Any] = {
            "liveness_check_timeout": liveness_check_timeout,
            "max_connection_lifetime": max_connection_lifetime,
            "connection_acquisition_timeout": connection_acquisition_timeout,
            "max_transaction_retry_time": max_transaction_retry_time,
            "keep_alive": keep_alive,
            **driver_config,
        }

    @property
    def auth(self) -> tuple[str, str]:
        return self.user, self._password

    def __repr__(self) -> str:
        return f"{type(self).__name__}(uri={self.uri!r}, user={self.user!r}, database={self.database!r})"

    def _unreachable(self, exc: BaseException) -> bool:
        # Only the type and the URI: a driver message can quote server-side detail.
        log.warning("naip.neo4j: %s is unreachable (%s)", self.uri, type(exc).__name__)
        return False
