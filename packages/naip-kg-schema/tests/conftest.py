from __future__ import annotations

import pytest
from kg_schema_fakes import FakeClient


@pytest.fixture
def fake() -> FakeClient:
    return FakeClient()
