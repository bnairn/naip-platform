"""naip-cost reads no environment variables, so it needs no naip-config dependency (naip.config.names agrees)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def test_reads_no_environment_variables():
    sources = sorted(SRC.rglob("*.py"))
    assert sources
    text = "\n".join(p.read_text(encoding="utf-8") for p in sources)
    assert not re.search(r"\bos\.environ\b|\bgetenv\b|\bnaip\.config\b|\bnames\.[A-Z]", text)
