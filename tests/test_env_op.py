"""`.env.op` holds only 1Password references, for exactly what dashboards/build.py reads (H11)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _entries() -> dict[str, str]:
    out = {}
    for line in (ROOT / ".env.op").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


def test_only_op_references():
    for key, value in _entries().items():
        assert value.startswith("op://"), f"{key} is not a 1Password reference"


def test_covers_what_build_py_reads():
    build = (ROOT / "dashboards" / "build.py").read_text()
    read = set(re.findall(r'os\.environ\["([A-Z_]+)"\]', build))
    assert read == set(_entries()), f"build.py reads {sorted(read)}"
