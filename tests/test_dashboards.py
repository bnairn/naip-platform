"""dashboards/build.py writes the committed JSON, including the one-screen ecosystem board."""

from __future__ import annotations

import json
import re
from pathlib import Path

from dashboards import build

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / "dashboards"
REQUESTED = ("ari", "chief-of-staff", "workgraph", "n886b-twin", "naip-invest", "naip-control")
ECOSYSTEM_PANELS = (
    "Runs per workload",
    "Failures and errors by component",
    "Last successful run per job",
    "Hours since last successful run",
    "Jobs with no successful run in $stale_hours hours",
    "LLM spend per workload",
    "Kill-switch events",
    "Alert events",
    "Recent kill-switch and alert events",
)
# Public dashboard JSON must not carry tokens, private hosts or personal data.
FORBIDDEN = re.compile(
    r"GRAFANA_SA_TOKEN|NAIP_EVENTS_TOKEN|glc_|Bearer |run\.app|nairn\.us|@neo4j\.|@yahoo\.",
    re.IGNORECASE,
)


def _boards() -> dict[str, dict]:
    return {d["uid"]: d for d in (build.ecosystem(), build.overview(), build.workload())}


def test_workloads_include_the_ecosystem():
    for name in REQUESTED:
        assert name in build.WORKLOADS
    assert "swon" in build.WORKLOADS


def test_ecosystem_has_the_requested_panels():
    board = build.ecosystem()
    titles = [p["title"] for p in board["panels"] if p["type"] != "row"]
    for title in ECOSYSTEM_PANELS:
        assert title in titles, title
    exprs = " ".join(t.get("expr", "") for p in board["panels"] for t in p.get("targets") or [])
    assert 'event="run"' in exprs and "cost_usd" in exprs
    assert 'event="kill"' in exprs and 'event="alert"' in exprs
    assert "unwrap ts" in exprs
    stale = next(p for p in board["panels"] if p["title"].startswith("Jobs with no successful"))
    assert "$stale_hours" in stale["targets"][0]["expr"] or "${stale_hours}" in stale["targets"][0]["expr"]
    hours = next(p for p in board["panels"] if p["title"] == "Hours since last successful run")
    steps = hours["fieldConfig"]["defaults"]["thresholds"]["steps"]
    assert any(s["color"] == "red" for s in steps)


def test_committed_json_matches_build_py():
    for uid, board in _boards().items():
        path = DASH / f"{uid}.json"
        assert path.is_file(), path
        committed = json.loads(path.read_text())
        assert committed == board, f"{path.name} is stale; run python dashboards/build.py"


def test_dashboard_json_has_no_secrets_or_private_hosts():
    for path in DASH.glob("*.json"):
        text = path.read_text()
        match = FORBIDDEN.search(text)
        assert match is None, f"{path.name} contains {match.group(0)!r}"
        if path.name != "alerts.json":
            assert "grafanacloud-logs" in text
    alerts_json = DASH / "alerts.json"
    if alerts_json.is_file():
        assert "grafanacloud-logs" in alerts_json.read_text()
