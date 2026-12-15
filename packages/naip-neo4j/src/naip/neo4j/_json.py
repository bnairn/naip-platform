"""``jsonable``: Neo4j values as JSON-safe Python values."""

from __future__ import annotations

import base64
import datetime as dt
from collections.abc import Mapping
from typing import Any

from neo4j import Record
from neo4j.graph import Node, Path, Relationship
from neo4j.spatial import Point
from neo4j.time import Date, DateTime, Duration, Time


def _node(node: Node) -> dict[str, Any]:
    return {"id": node.element_id, "labels": sorted(node.labels), "properties": jsonable(dict(node.items()))}


def _relationship(rel: Relationship) -> dict[str, Any]:
    return {"id": rel.element_id, "type": rel.type,
            "start": rel.start_node.element_id if rel.start_node is not None else None,
            "end": rel.end_node.element_id if rel.end_node is not None else None,
            "properties": jsonable(dict(rel.items()))}


def jsonable(value: Any) -> Any:
    """``value`` with every Neo4j type turned into something ``json.dumps`` accepts.

    - ``Node``: ``{"id", "labels", "properties"}``; ``Relationship``: ``{"id", "type", "start", "end",
      "properties"}`` (``start``/``end`` are element ids); ``Path``: ``{"nodes", "relationships"}``.
    - ``DateTime``, ``Date``, ``Time`` and ``Duration`` (and Python's ``datetime``, ``date``, ``time``): ISO 8601
      strings. A Python ``timedelta`` becomes seconds.
    - ``Point``: ``{"srid", "coordinates"}``. ``bytes``: base64. A ``Record``: a dict.
    - Lists, tuples, sets and maps are converted recursively (map keys become strings). Anything else that
      isn't ``None``, a bool, a number or a string becomes ``str(value)``.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Node):
        return _node(value)
    if isinstance(value, Relationship):
        return _relationship(value)
    if isinstance(value, Path):
        return {"nodes": [_node(n) for n in value.nodes], "relationships": [_relationship(r) for r in value.relationships]}
    if isinstance(value, (DateTime, Date, Time, Duration)):  # Duration is a tuple: before the sequence case
        return value.iso_format()
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, Point):  # also a tuple
        return {"srid": value.srid, "coordinates": [float(c) for c in value]}
    if isinstance(value, Record):  # also a tuple
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    return str(value)
