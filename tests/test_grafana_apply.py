"""Grafana apply workflow and live-rule read-back. Fakes only; no network."""

from __future__ import annotations

from pathlib import Path

from dashboards import alerts, build, verify_live_rules

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "grafana-apply.yml"
CHECKOUT = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
SETUP_UV = "astral-sh/setup-uv@d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86"


class FakeGrafana:
    def __init__(self, rules: dict[str, dict | None]) -> None:
        self.rules = rules
        self.paths: list[str] = []

    def request(self, method: str, path: str, body=None, *, allow_404: bool = False):
        assert method == "GET"
        self.paths.append(path)
        uid = path.rsplit("/", 1)[-1]
        rule = self.rules.get(uid)
        if rule is None and allow_404:
            return None
        return rule


def _live_rules(*, paused: bool) -> dict[str, dict]:
    return {uid: {"uid": uid, "isPaused": paused} for uid in verify_live_rules.live_rule_uids()}


def test_live_rule_uids_are_the_five_committed_live_rules():
    assert verify_live_rules.live_rule_uids() == (
        "naip-invest-live-plan-missed",
        "naip-invest-live-plan-core-missed",
        "naip-invest-live-watch-missed",
        "naip-invest-live-report-missed",
        "naip-invest-live-jobs-failed",
    )


def test_read_back_accepts_paused_live_rules():
    api = FakeGrafana(_live_rules(paused=True))
    assert verify_live_rules.verify_live_rules(api, expect_paused=True) == []
    assert api.paths == [f"/api/v1/provisioning/alert-rules/{uid}" for uid in verify_live_rules.live_rule_uids()]


def test_read_back_fails_when_any_live_rule_is_unpaused():
    rules = _live_rules(paused=True)
    rules["naip-invest-live-watch-missed"] = {"uid": "naip-invest-live-watch-missed", "isPaused": False}
    problems = verify_live_rules.verify_live_rules(FakeGrafana(rules), expect_paused=True)
    assert problems == ["naip-invest-live-watch-missed: unpaused, expected paused"]


def test_read_back_fails_when_a_live_rule_is_missing():
    rules = _live_rules(paused=True)
    del rules["naip-invest-live-jobs-failed"]
    problems = verify_live_rules.verify_live_rules(FakeGrafana(rules), expect_paused=True)
    assert problems == ["naip-invest-live-jobs-failed: missing"]


def test_read_back_follows_live_alerts_paused(monkeypatch):
    monkeypatch.setattr(alerts, "LIVE_ALERTS_PAUSED", False)
    assert verify_live_rules.verify_live_rules(FakeGrafana(_live_rules(paused=False))) == []
    problems = verify_live_rules.verify_live_rules(FakeGrafana(_live_rules(paused=True)))
    assert problems[0].startswith("naip-invest-live-plan-missed:")


def test_verify_cli_skips_printing_the_token(monkeypatch, tmp_path, capsys):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GRAFANA_URL", "https://example.grafana.net")
    monkeypatch.setenv("GRAFANA_SA_TOKEN", "fake-token")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(verify_live_rules.alerts, "Grafana", lambda url, token: FakeGrafana(_live_rules(paused=True)))
    assert verify_live_rules.main() == 0
    out = capsys.readouterr()
    assert "fake-token" not in out.out and "fake-token" not in out.err
    text = summary.read_text()
    assert "fake-token" not in text
    assert "All 5 live rules are paused" in text


def test_verify_cli_requires_both_secrets(monkeypatch, capsys):
    monkeypatch.delenv("GRAFANA_URL", raising=False)
    monkeypatch.delenv("GRAFANA_SA_TOKEN", raising=False)
    assert verify_live_rules.main() == 2
    assert "GRAFANA_SA_TOKEN" in capsys.readouterr().err


def test_ci_apply_log_omits_the_grafana_url(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CI", "true")
    line = build.apply_log_line("naip-ecosystem", "success", "https://example.grafana.net", "/d/naip-ecosystem")
    assert line == "naip-ecosystem success"
    assert "example.grafana.net" not in line
    assert "https://" not in line


def test_local_apply_log_may_include_the_grafana_url(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    line = build.apply_log_line("naip-overview", "success", "https://example.grafana.net/", "/d/naip-overview")
    assert line == "naip-overview success https://example.grafana.net/d/naip-overview"


def test_grafana_apply_workflow_is_main_only_and_pinned():
    text = WORKFLOW.read_text(encoding="utf-8")
    trigger = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    jobs = text.split("\njobs:\n", 1)[1]
    require_main, apply = jobs.split("\n  apply:\n", 1)
    assert "pull_request" not in trigger
    assert "pull_request_target" not in trigger
    assert "branches: [main]" in trigger
    assert "dashboards/**" in text
    assert "workflow_dispatch:" in text
    assert "Grafana apply runs only from main" in require_main
    assert "concurrency:" not in text.split("\njobs:\n", 1)[0]
    assert "concurrency:" not in require_main
    assert "environment:" not in require_main
    assert "needs: require-main" in apply
    assert "environment: grafana-apply" in apply
    assert "group: grafana-apply" in apply
    assert "cancel-in-progress: false" in apply
    assert "permissions:\n  contents: read" in text
    assert "persist-credentials: false" in apply
    assert CHECKOUT in text
    assert SETUP_UV in text
    assert "uses: actions/checkout@v" not in text
    assert "uses: astral-sh/setup-uv@v" not in text
    assert "GRAFANA_URL" in text and "GRAFANA_SA_TOKEN" in text
    assert "Grafana apply skipped" in text
    assert "environment secrets" in text
    assert "repository secrets" not in text
    assert "dashboards/build.py --apply" in text
    assert "dashboards/verify_live_rules.py" in text
    assert "git status --porcelain -- dashboards" in text
