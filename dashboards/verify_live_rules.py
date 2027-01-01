"""Read back the five naip-invest live Grafana alert rules after an apply.

Fails when a live rule is missing, or when its pause state does not match
LIVE_ALERTS_PAUSED. While that setting is True, any unpaused live rule fails.
Prints rule UIDs and pause state only. Never prints GRAFANA_SA_TOKEN.

    uv run python dashboards/verify_live_rules.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

try:
    from dashboards import alerts
except ImportError:  # `python3 dashboards/verify_live_rules.py` puts dashboards/ on sys.path
    import alerts

LIVE_UID_PREFIX = "naip-invest-live-"


def live_rule_uids() -> tuple[str, ...]:
    uids = tuple(rule["uid"] for rule in alerts.rules() if str(rule["uid"]).startswith(LIVE_UID_PREFIX))
    if len(uids) != 5:
        raise RuntimeError(f"expected 5 live alert rules, found {len(uids)}")
    return uids


def verify_live_rules(api: alerts.Grafana, *, expect_paused: bool | None = None) -> list[str]:
    """Return problems found while reading the live rules. Empty means the read-back matched."""
    expect = alerts.LIVE_ALERTS_PAUSED if expect_paused is None else expect_paused
    problems: list[str] = []
    for uid in live_rule_uids():
        rule = api.request("GET", f"/api/v1/provisioning/alert-rules/{uid}", allow_404=True)
        if not isinstance(rule, dict):
            problems.append(f"{uid}: missing")
            continue
        paused = rule.get("isPaused")
        if paused is not expect:
            state = "unpaused" if paused is False else f"isPaused={paused!r}"
            wanted = "paused" if expect else "unpaused"
            problems.append(f"{uid}: {state}, expected {wanted}")
    return problems


def _summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    url = os.environ.get("GRAFANA_URL", "").strip()
    token = os.environ.get("GRAFANA_SA_TOKEN", "").strip()
    if not url or not token:
        print("GRAFANA_URL and GRAFANA_SA_TOKEN must both be set", file=sys.stderr)
        return 2
    api = alerts.Grafana(url, token)
    problems = verify_live_rules(api)
    expect = "paused" if alerts.LIVE_ALERTS_PAUSED else "unpaused"
    if problems:
        print("live alert read-back failed:")
        for problem in problems:
            print(f"  {problem}")
        _summary([
            "## Grafana live alert read-back",
            "",
            f"Expected each live rule to be {expect} (`LIVE_ALERTS_PAUSED={alerts.LIVE_ALERTS_PAUSED}`).",
            "",
            *[f"- {problem}" for problem in problems],
        ])
        return 1
    print(f"live alert read-back ok: {len(live_rule_uids())} rules {expect}")
    _summary([
        "## Grafana live alert read-back",
        "",
        f"All 5 live rules are {expect} (`LIVE_ALERTS_PAUSED={alerts.LIVE_ALERTS_PAUSED}`).",
        "",
        *[f"- `{uid}`: {expect}" for uid in live_rule_uids()],
    ])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
