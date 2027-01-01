"""dashboards/alerts.py: naip-invest paper job Grafana alerts as code. Fakes only; no network."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

import pytest

from dashboards import alerts

ROOT = Path(__file__).resolve().parents[1]
DASH = ROOT / "dashboards"
FORBIDDEN = (
    "GRAFANA_SA_TOKEN", "NAIP_EVENTS_TOKEN", "NAIP_ALERT_NTFY_TOKEN", "authorization_credentials",
    "glc_", "Bearer ", "ntfy.sh/",
)


def test_committed_alerts_json_matches_alerts_py():
    path = DASH / "alerts.json"
    assert path.is_file(), path
    committed = json.loads(path.read_text())
    assert committed == alerts.bundle(), "alerts.json is stale; run python dashboards/build.py"


def test_one_missed_rule_per_job_and_one_failed_rule():
    rules = {r["uid"]: r for r in alerts.rules()}
    for environment in alerts.ENVIRONMENTS:
        for job in alerts.JOBS:
            uid = f"naip-invest-{job}-missed" if environment == "paper" else f"naip-invest-live-{job}-missed"
            rule = rules[uid]
            expr = rule["data"][0]["model"]["expr"]
            assert f'name="{job}"' in expr
            assert 'status="ok"' in expr
            assert 'workload="naip-invest"' in expr
            assert f'environment="{environment}"' in expr
            assert "or vector(0)" in expr
            assert rule["noDataState"] == "Alerting"
            assert rule["execErrState"] == "Alerting"
            assert rule["data"][2]["model"]["conditions"][0]["evaluator"]["type"] == "lt"
            mute = f"naip-invest-{job}-window" if environment == "paper" else f"naip-invest-live-{job}-window"
            assert rule["notification_settings"]["mute_time_intervals"] == [mute]
            assert rule["isPaused"] is (environment == "live" and alerts.LIVE_ALERTS_PAUSED)
        failed_uid = "naip-invest-jobs-failed" if environment == "paper" else "naip-invest-live-jobs-failed"
        failed = rules[failed_uid]
        expr = failed["data"][0]["model"]["expr"]
        assert 'status="error"' in expr
        assert f'environment="{environment}"' in expr
        assert "plan-core" in expr and "watch" in expr
        assert failed["noDataState"] == "OK"
        assert failed["execErrState"] == "Alerting"
        assert failed["data"][2]["model"]["conditions"][0]["evaluator"]["type"] == "gt"
        assert failed["isPaused"] is (environment == "live" and alerts.LIVE_ALERTS_PAUSED)


def test_mute_timings_are_weekday_windows_in_new_york():
    timings = {t["name"]: t for t in alerts.mute_timings()}
    plan = timings["naip-invest-plan-window"]["time_intervals"]
    assert {"weekdays": ["saturday", "sunday"], "location": "America/New_York"} in plan
    starts = [i["times"][0]["end_time"] for i in plan if i.get("times") and i["times"][0]["start_time"] == "00:00"]
    assert starts == ["10:15"]
    watch = timings["naip-invest-watch-window"]["time_intervals"]
    weekday_times = [i["times"][0] for i in watch if i.get("times")]
    assert {"start_time": "00:00", "end_time": "09:15"} in weekday_times
    assert {"start_time": "16:10", "end_time": "23:59"} in weekday_times
    live_plan = timings["naip-invest-live-plan-window"]["time_intervals"]
    assert {"weekdays": ["saturday", "sunday"], "location": "America/New_York"} in live_plan
    live_starts = [i["times"][0]["end_time"] for i in live_plan
                   if i.get("times") and i["times"][0]["start_time"] == "00:00"]
    assert live_starts == ["10:15"]
    live_watch = timings["naip-invest-live-watch-window"]["time_intervals"]
    live_watch_times = [i["times"][0] for i in live_watch if i.get("times")]
    assert {"start_time": "00:00", "end_time": "09:15"} in live_watch_times
    assert {"start_time": "16:10", "end_time": "23:59"} in live_watch_times
    assert "naip-invest-live-failed-window" in timings


def _minutes(hhmm: str) -> int:
    hours, mins = (int(part) for part in hhmm.split(":"))
    return hours * 60 + mins


def test_daily_lookback_covers_the_rest_of_the_day_without_yesterday():
    day_end = _minutes("23:59")
    for job, spec in alerts.SCHEDULE.items():
        if spec["kind"] != "daily":
            continue
        ran = _minutes(spec["at"])
        lookback_min = spec["lookback_s"] // 60
        first_unmuted = ran + spec["grace_min"]
        # At 23:59 the lookback must still include today's scheduled success.
        assert day_end - lookback_min <= ran, job
        # At the first unmuted minute, the window must not reach yesterday's run.
        assert first_unmuted - lookback_min > ran - 24 * 60, job
        rule = next(r for r in alerts.rules() if r["uid"] == f"naip-invest-{job}-missed")
        window = f"{lookback_min // 60}h" if lookback_min % 60 == 0 else f"{lookback_min}m"
        assert f"[{window}]" in rule["data"][0]["model"]["expr"]
        assert rule["data"][0]["relativeTimeRange"]["from"] == spec["lookback_s"]


def test_live_pause_follows_the_explicit_setting(monkeypatch):
    assert alerts.LIVE_ALERTS_PAUSED is True
    assert all(rule["isPaused"] for rule in alerts.rules() if rule["labels"]["environment"] == "live")
    monkeypatch.setattr(alerts, "LIVE_ALERTS_PAUSED", False)
    live = [rule for rule in alerts.rules() if rule["labels"]["environment"] == "live"]
    paper = [rule for rule in alerts.rules() if rule["labels"]["environment"] == "paper"]
    assert live and all(rule["isPaused"] is False for rule in live)
    assert all(rule["isPaused"] is False for rule in paper)


def test_alerts_json_has_no_secrets_or_topic_urls():
    text = (DASH / "alerts.json").read_text()
    for needle in FORBIDDEN:
        assert needle not in text, needle
    assert alerts.CONTACT_POINT in text
    bundle = json.loads(text)
    assert "url" not in bundle["contactPoint"]["settings"]


def test_ntfy_webhook_url_adds_grafana_template():
    assert alerts.ntfy_webhook_url("https://ntfy.example/topic") == (
        "https://ntfy.example/topic?template=grafana")
    assert "template=grafana" in alerts.ntfy_webhook_url("https://ntfy.example/topic?template=grafana")


class _Resp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        if self._payload is None:
            return b""
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeGrafana:
    def __init__(self, contact_points=None):
        self.contact_points = list(contact_points or [])
        self.folder = None
        self.mutes: dict[str, dict] = {}
        self.rules: dict[str, dict] = {}
        self.policy = {"receiver": "grafana-default-email", "routes": [
            {"receiver": "ops-email", "object_matchers": [["team", "=", "ops"]]},
        ]}
        self.calls: list[tuple[str, str]] = []

    def urlopen(self, req, timeout=30):
        method, path = req.get_method(), req.full_url.split("grafana.test", 1)[-1]
        self.calls.append((method, path))
        self.headers = getattr(self, "headers", [])
        self.headers.append(req.get_header("X-disable-provenance"))
        body = json.loads(req.data.decode()) if req.data else None
        if path == "/api/v1/provisioning/contact-points" and method == "GET":
            return _Resp(self.contact_points)
        if path == "/api/v1/provisioning/contact-points" and method == "POST":
            created = dict(body)
            created["uid"] = "cp-new"
            self.contact_points.append(created)
            return _Resp(created, 202)
        if path == f"/api/folders/{alerts.FOLDER_UID}" and method == "GET":
            if self.folder is None:
                raise urllib.error.HTTPError(req.full_url, 404, "missing", hdrs=None, fp=io.BytesIO())
            return _Resp(self.folder)
        if path == "/api/folders" and method == "POST":
            self.folder = body
            return _Resp(body)
        if path.startswith("/api/v1/provisioning/mute-timings/") and method == "GET":
            name = path.rsplit("/", 1)[-1]
            if name not in self.mutes:
                raise urllib.error.HTTPError(req.full_url, 404, "missing", hdrs=None, fp=io.BytesIO())
            return _Resp(self.mutes[name])
        if path == "/api/v1/provisioning/mute-timings" and method == "POST":
            self.mutes[body["name"]] = body
            return _Resp(body, 201)
        if path.startswith("/api/v1/provisioning/mute-timings/") and method == "PUT":
            name = path.rsplit("/", 1)[-1]
            self.mutes[name] = body
            return _Resp(body)
        if path.startswith("/api/v1/provisioning/alert-rules/") and method == "GET":
            uid = path.rsplit("/", 1)[-1]
            if uid not in self.rules:
                raise urllib.error.HTTPError(req.full_url, 404, "missing", hdrs=None, fp=io.BytesIO())
            return _Resp(self.rules[uid])
        if path == "/api/v1/provisioning/alert-rules" and method == "POST":
            self.rules[body["uid"]] = body
            return _Resp(body, 201)
        if path.startswith("/api/v1/provisioning/alert-rules/") and method == "PUT":
            uid = path.rsplit("/", 1)[-1]
            self.rules[uid] = body
            return _Resp(body)
        if path == "/api/v1/provisioning/policies" and method == "GET":
            return _Resp(self.policy)
        if path == "/api/v1/provisioning/policies" and method == "PUT":
            self.policy = body
            return _Resp({"message": "ok"}, 202)
        raise AssertionError(f"unexpected {method} {path}")


def test_apply_reuses_existing_ntfy_contact_point(monkeypatch):
    fake = FakeGrafana(contact_points=[{"name": "Bryan ntfy", "type": "webhook",
                                        "settings": {"url": "https://ntfy.example/existing"}}])
    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake.urlopen)
    monkeypatch.delenv(alerts.NTFY_URL_ENV, raising=False)
    receiver = alerts.apply("https://grafana.test", "tok")
    assert receiver == "Bryan ntfy"
    assert set(fake.rules) == {r["uid"] for r in alerts.rules()}
    assert all(r["notification_settings"]["receiver"] == "Bryan ntfy" for r in fake.rules.values())
    receivers = [r["receiver"] for r in fake.policy["routes"]]
    assert "ops-email" in receivers and "Bryan ntfy" in receivers
    assert fake.folder["uid"] == alerts.FOLDER_UID
    assert ("POST", "/api/v1/provisioning/contact-points") not in fake.calls
    assert fake.headers and all(value is None for value in fake.headers)


def test_apply_creates_contact_point_from_env_without_printing_secrets(monkeypatch, capsys):
    fake = FakeGrafana()
    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake.urlopen)
    monkeypatch.setenv(alerts.NTFY_URL_ENV, "https://ntfy.example/paper-topic")
    monkeypatch.setenv(alerts.NTFY_TOKEN_ENV, "tk_test")
    receiver = alerts.apply("https://grafana.test", "tok")
    assert receiver == alerts.CONTACT_POINT
    created = fake.contact_points[0]
    assert created["settings"]["url"] == "https://ntfy.example/paper-topic?template=grafana"
    assert created["settings"]["authorization_credentials"] == "tk_test"
    out = capsys.readouterr().out
    assert "tk_test" not in out
    assert "paper-topic" not in out
    assert "https://ntfy.example" not in out


def test_apply_without_contact_point_or_url_fails(monkeypatch):
    fake = FakeGrafana()
    monkeypatch.setattr(alerts.urllib.request, "urlopen", fake.urlopen)
    monkeypatch.delenv(alerts.NTFY_URL_ENV, raising=False)
    with pytest.raises(RuntimeError, match="NAIP_ALERT_NTFY_URL"):
        alerts.apply("https://grafana.test", "tok")


def test_build_writes_alerts_json(tmp_path):
    path = alerts.write(tmp_path)
    assert json.loads(path.read_text()) == alerts.bundle()
