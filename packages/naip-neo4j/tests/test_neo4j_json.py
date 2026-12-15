"""``jsonable`` turns every Neo4j value type into something ``json.dumps`` accepts."""

from __future__ import annotations

import datetime as dt
import json

from neo4j import Record
from neo4j.graph import Graph, Node, Path, Relationship
from neo4j.spatial import CartesianPoint, WGS84Point
from neo4j.time import Date, DateTime, Duration, Time

from naip.neo4j import jsonable


def _graph() -> tuple[Node, Node, Relationship]:
    graph = Graph()
    ada = Node(graph, "4:abc:1", 1, ["Person", "Admin"], {"name": "Ada", "born": Date(1815, 12, 10)})
    bob = Node(graph, "4:abc:2", 2, ["Person"], {"name": "Bob"})
    knows = graph.relationship_type("KNOWS")(graph, "5:abc:9", 9, {"since": DateTime(2020, 1, 2, 3, 4, 5)})
    knows._start_node, knows._end_node = ada, bob
    return ada, bob, knows


def test_every_type_passes_through_json_dumps():
    ada, _, knows = _graph()
    record = Record({
        "node": ada,
        "rel": knows,
        "path": Path(ada, knows),
        "datetime": DateTime(2026, 12, 15, 9, 30, 0, tzinfo=dt.UTC),
        "date": Date(2026, 12, 15),
        "time": Time(9, 30, 0),
        "duration": Duration(months=1, days=2, seconds=3),
        "point": WGS84Point((-122.4, 37.8)),
        "nested": {"list": [Date(2026, 1, 1), {"inner": Duration(hours=1)}], 7: (1, 2)},
        "py": [dt.datetime(2026, 1, 1, 12, 0), dt.date(2026, 1, 1), dt.time(8, 0), dt.timedelta(minutes=1.5)],
        "bytes": b"\x00\x01",
        "scalars": [None, True, 1, 1.5, "s"],
        "other": {1, 2},
        "object": object,
    })
    out = jsonable(record)
    json.dumps(out)  # the acceptance check

    assert out["node"] == {"id": "4:abc:1", "labels": ["Admin", "Person"],
                           "properties": {"name": "Ada", "born": "1815-12-10"}}
    assert out["rel"] == {"id": "5:abc:9", "type": "KNOWS", "start": "4:abc:1", "end": "4:abc:2",
                          "properties": {"since": "2020-01-02T03:04:05.000000000"}}
    assert [n["id"] for n in out["path"]["nodes"]] == ["4:abc:1", "4:abc:2"]
    assert [r["type"] for r in out["path"]["relationships"]] == ["KNOWS"]
    assert out["datetime"].startswith("2026-12-15T09:30:00")
    assert out["date"] == "2026-12-15"
    assert out["time"].startswith("09:30:00")
    assert out["duration"] == "P1M2DT3S"
    assert out["point"] == {"srid": 4326, "coordinates": [-122.4, 37.8]}
    assert out["nested"] == {"list": ["2026-01-01", {"inner": "PT1H"}], "7": [1, 2]}
    assert out["py"] == ["2026-01-01T12:00:00", "2026-01-01", "08:00:00", 90.0]
    assert out["bytes"] == "AAE="
    assert out["scalars"] == [None, True, 1, 1.5, "s"]
    assert sorted(out["other"]) == [1, 2]
    assert out["object"] == str(object)


def test_cartesian_point_and_plain_values():
    assert jsonable(CartesianPoint((1, 2, 3))) == {"srid": 9157, "coordinates": [1.0, 2.0, 3.0]}
    assert jsonable("x") == "x"
    assert jsonable([]) == []


def test_a_relationship_without_its_end_nodes():
    graph = Graph()
    rel = graph.relationship_type("R")(graph, "5:x:1", 1, {})
    assert jsonable(rel) == {"id": "5:x:1", "type": "R", "start": None, "end": None, "properties": {}}
