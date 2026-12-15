"""Against a real Neo4j. Skipped unless NEO4J_URI is set (with NEO4J_USERNAME and NEO4J_PASSWORD).

It writes nodes labelled ``NaipNeo4jIntegrationTest`` and deletes them again, so point it at a scratch
database, not production.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest

from naip.neo4j import AsyncNeo4j, Neo4j, jsonable

pytestmark = pytest.mark.skipif(not os.environ.get("NEO4J_URI"), reason="NEO4J_URI is not set")

LABEL = "NaipNeo4jIntegrationTest"


def test_read_write_batch_and_async_read():
    run = uuid.uuid4().hex
    with Neo4j() as client:
        assert client.verify() is True
        try:
            counts = client.write(f"CREATE (n:{LABEL} {{run: $run, id: -1, at: datetime()}})", run=run)
            assert counts["nodes_created"] == 1
            sent = client.batch(f"UNWIND $rows AS row CREATE (:{LABEL} {{run: $run, id: row}})", range(2500),
                                batch_size=1000, run=run)
            assert sent == 2500
            rows = client.read(f"MATCH (n:{LABEL} {{run: $run}}) RETURN count(n) AS c", run=run)
            assert rows == [{"c": 2501}]
            node = client.read(f"MATCH (n:{LABEL} {{run: $run, id: -1}}) RETURN n", run=run)[0]["n"]
            json.dumps(jsonable(node))

            async def async_read() -> list[dict]:
                async with AsyncNeo4j() as aclient:
                    assert await aclient.verify() is True
                    return await aclient.read(f"MATCH (n:{LABEL} {{run: $run}}) RETURN count(n) AS c", run=run)

            assert asyncio.run(async_read()) == [{"c": 2501}]
        finally:
            client.write(f"MATCH (n:{LABEL} {{run: $run}}) DETACH DELETE n", run=run)
