from __future__ import annotations

import logging

import pytest
from slack_helpers import Records


@pytest.fixture
def logs():
    """Every log record from every logger (root handler at DEBUG), restored afterwards."""
    handler = Records()
    root = logging.getLogger()
    old_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield handler
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
