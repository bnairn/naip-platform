"""Grafana alert rules for naip-invest paper and live jobs, as code.

Jobs (naip-invest `jobs.py` / Cloud Scheduler, America/New_York, Monday-Friday):
  plan       09:45  RunContext name `plan`
  plan-core  14:30  RunContext name `plan-core`
  watch      every 5 minutes 09:00-15:55  RunContext name `watch`
  report     16:15  RunContext name `report`

Each run emits a naip-obs `run` event: workload `naip-invest`, environment `paper` or `live`,
`name` = the job, `status` `ok` or `error`. Holiday skips still emit `status=ok`.
Live rules follow LIVE_ALERTS_PAUSED. The committed default is paused, so applying them
before the live jobs exist does not page. To unpause: set LIVE_ALERTS_PAUSED = False,
run `python dashboards/build.py`, apply, and verify the live rules are unpaused. To roll
back, set it True again, regenerate, and apply.

    python dashboards/build.py            # writes dashboards/alerts.json with the dashboards
    python dashboards/build.py --apply    # also provisions alerts (GRAFANA_URL, GRAFANA_SA_TOKEN)
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

DS_UID = "grafanacloud-logs"
DS = {"type": "loki", "uid": DS_UID}
SEL = '{service_namespace="naip"}'
WORKLOAD = "naip-invest"
ENVIRONMENT = "paper"
ENVIRONMENTS = ("paper", "live")
FOLDER_UID = "naip-alerts"
FOLDER_TITLE = "naip alerts"
RULE_GROUP = "naip-invest-paper-jobs"
CONTACT_POINT = "naip-ntfy"
NTFY_URL_ENV = "NAIP_ALERT_NTFY_URL"
NTFY_TOKEN_ENV = "NAIP_ALERT_NTFY_TOKEN"
TZ = "America/New_York"
JOBS = ("plan", "plan-core", "watch", "report")
# Single switch for every live rule. True keeps live alerts paused. Set False, regenerate
# alerts.json, and apply only after the live schedulers exist. Set True again to re-pause.
LIVE_ALERTS_PAUSED = True
DAY_END = "23:59"

# Cloud Scheduler (naip-invest scripts/deploy/paper.sh). Grace covers the job timeout plus
# scheduler jitter: plan 900s, the others 600s/240s. Daily lookbacks must still include that
# day's success at 23:59 ET, and must not reach the previous weekday's run.
SCHEDULE = {
    "plan": {"kind": "daily", "at": "09:45", "grace_min": 30, "lookback_s": 15 * 3600},
    "plan-core": {"kind": "daily", "at": "14:30", "grace_min": 30, "lookback_s": 10 * 3600},
    "watch": {"kind": "interval", "every_min": 5, "start": "09:00", "end": "15:55",
              "grace_min": 15, "lookback_s": 15 * 60},
    "report": {"kind": "daily", "at": "16:15", "grace_min": 30, "lookback_s": 9 * 3600},
}


def _add_minutes(hhmm: str, minutes: int) -> str:
    hours, mins = (int(p) for p in hhmm.split(":"))
    total = hours * 60 + mins + minutes
    return f"{total // 60:02d}:{total % 60:02d}"


def _rule_group(environment: str) -> str:
    return f"naip-invest-{environment}-jobs"


def _uid(environment: str, name: str) -> str:
    if environment == "paper":
        return f"naip-invest-{name}"
    return f"naip-invest-{environment}-{name}"


def _run_selector(job: str | None = None, status: str | None = None, environment: str = ENVIRONMENT) -> str:
    parts = [SEL, '| event="run"', f'| workload="{WORKLOAD}"', f'| environment="{environment}"']
    if job:
        parts.append(f'| name="{job}"')
    else:
        parts.append(f'| name=~"{"|".join(JOBS)}"')
    if status:
        parts.append(f'| status="{status}"')
    return " ".join(parts)


def missed_query(job: str, environment: str = ENVIRONMENT) -> str:
    lookback = SCHEDULE[job]["lookback_s"]
    window = f"{lookback // 60}m" if lookback % 3600 else f"{lookback // 3600}h"
    return f'sum(count_over_time({_run_selector(job, "ok", environment)} [{window}])) or vector(0)'


def failed_query(environment: str = ENVIRONMENT) -> str:
    return f'sum(count_over_time({_run_selector(status="error", environment=environment)} [15m])) or vector(0)'


def _loki_query(expr: str, lookback_s: int) -> dict:
    return {
        "refId": "A",
        "queryType": "instant",
        "relativeTimeRange": {"from": lookback_s, "to": 0},
        "datasourceUid": DS_UID,
        "model": {
            "datasource": DS,
            "expr": expr,
            "instant": True,
            "intervalMs": 1000,
            "maxDataPoints": 43200,
            "queryType": "instant",
            "refId": "A",
        },
    }


def _reduce() -> dict:
    return {
        "refId": "B",
        "queryType": "",
        "relativeTimeRange": {"from": 0, "to": 0},
        "datasourceUid": "__expr__",
        "model": {
            "datasource": {"type": "__expr__", "uid": "__expr__"},
            "expression": "A",
            "intervalMs": 1000,
            "maxDataPoints": 43200,
            "reducer": "last",
            "refId": "B",
            "type": "reduce",
        },
    }


def _threshold(op: str, value: float) -> dict:
    return {
        "refId": "C",
        "queryType": "",
        "relativeTimeRange": {"from": 0, "to": 0},
        "datasourceUid": "__expr__",
        "model": {
            "conditions": [{
                "evaluator": {"params": [value], "type": op},
                "operator": {"type": "and"},
                "query": {"params": ["B"]},
                "reducer": {"params": [], "type": "last"},
                "type": "query",
            }],
            "datasource": {"type": "__expr__", "uid": "__expr__"},
            "expression": "B",
            "intervalMs": 1000,
            "maxDataPoints": 43200,
            "refId": "C",
            "type": "threshold",
        },
    }


def _rule(*, uid: str, title: str, expr: str, lookback_s: int, op: str, threshold: float,
          no_data: str, mute: str, summary: str, job: str | None = None,
          environment: str = ENVIRONMENT, paused: bool = False) -> dict:
    group = _rule_group(environment)
    labels = {
        "workload": WORKLOAD,
        "environment": environment,
        "severity": "critical",
        "alert_group": group,
    }
    if job:
        labels["job"] = job
    return {
        "uid": uid,
        "title": title,
        "ruleGroup": group,
        "folderUID": FOLDER_UID,
        "orgId": 1,
        "condition": "C",
        "noDataState": no_data,
        "execErrState": "Alerting",
        "for": "5m" if job == "watch" or job is None else "0s",
        "isPaused": paused,
        "data": [_loki_query(expr, lookback_s), _reduce(), _threshold(op, threshold)],
        "labels": labels,
        "annotations": {
            "summary": summary,
            "description": summary,
        },
        "notification_settings": {
            "receiver": CONTACT_POINT,
            "mute_time_intervals": [mute],
        },
    }


def mute_outside_weekdays(name: str, start: str, end: str) -> dict:
    """Mute Saturday, Sunday, and weekday times outside [start, end) in America/New_York."""
    intervals: list[dict] = [
        {"weekdays": ["saturday", "sunday"], "location": TZ},
        {"weekdays": ["monday:friday"], "times": [{"start_time": "00:00", "end_time": start}],
         "location": TZ},
    ]
    if end < "23:59":
        intervals.append({"weekdays": ["monday:friday"],
                          "times": [{"start_time": end, "end_time": "23:59"}],
                          "location": TZ})
    return {"name": name, "time_intervals": intervals}


def mute_timings() -> list[dict]:
    out = []
    for environment in ENVIRONMENTS:
        for job, spec in SCHEDULE.items():
            if spec["kind"] == "daily":
                start = _add_minutes(spec["at"], spec["grace_min"])
                end = "23:59"
            else:
                start = _add_minutes(spec["start"], spec["grace_min"])
                end = _add_minutes(spec["end"], spec["grace_min"])
            out.append(mute_outside_weekdays(_uid(environment, f"{job}-window"), start, end))
        out.append(mute_outside_weekdays(_uid(environment, "failed-window"), "09:00", "17:00"))
    return out


def missed_rules() -> list[dict]:
    rules = []
    for environment in ENVIRONMENTS:
        for job, spec in SCHEDULE.items():
            if spec["kind"] == "daily":
                when = f"{spec['at']} {TZ} weekdays, grace {spec['grace_min']} min"
            else:
                when = (f"every {spec['every_min']} min {spec['start']}-{spec['end']} {TZ} weekdays, "
                        f"grace {spec['grace_min']} min")
            rules.append(_rule(
                uid=_uid(environment, f"{job}-missed"),
                title=f"naip-invest {environment} {job} missed",
                expr=missed_query(job, environment),
                lookback_s=spec["lookback_s"],
                op="lt",
                threshold=1,
                no_data="Alerting",
                mute=_uid(environment, f"{job}-window"),
                summary=(f"No successful naip-invest {environment} `{job}` run ({when}). "
                         "Missing Loki data also alerts."),
                job=job,
                environment=environment,
                paused=environment == "live" and LIVE_ALERTS_PAUSED,
            ))
    return rules


def failed_rule(environment: str = ENVIRONMENT) -> dict:
    return _rule(
        uid=_uid(environment, "jobs-failed"),
        title=f"naip-invest {environment} job failed",
        expr=failed_query(environment),
        lookback_s=15 * 60,
        op="gt",
        threshold=0,
        no_data="OK",
        mute=_uid(environment, "failed-window"),
        summary=f"A naip-invest {environment} job emitted a run event with status=error.",
        environment=environment,
        paused=environment == "live" and LIVE_ALERTS_PAUSED,
    )


def rules() -> list[dict]:
    return [*missed_rules(), *(failed_rule(environment) for environment in ENVIRONMENTS)]


def contact_point_template() -> dict:
    """Committed shape only. The topic URL and token are filled in at apply time."""
    return {
        "name": CONTACT_POINT,
        "type": "webhook",
        "disableResolveMessage": False,
        "settings": {"httpMethod": "POST"},
    }


def policy_route(receiver: str, environment: str = ENVIRONMENT) -> dict:
    return {
        "receiver": receiver,
        "object_matchers": [["workload", "=", WORKLOAD], ["environment", "=", environment]],
        "group_by": ["alertname", "job"],
        "continue": True,
    }


def bundle() -> dict:
    return {
        "folder": {"uid": FOLDER_UID, "title": FOLDER_TITLE},
        "ruleGroup": RULE_GROUP,
        "datasourceUid": DS_UID,
        "contactPoint": contact_point_template(),
        "muteTimings": mute_timings(),
        "rules": rules(),
        "policyRoute": policy_route(CONTACT_POINT),
        "policyRoutes": [policy_route(CONTACT_POINT, environment) for environment in ENVIRONMENTS],
        "notes": {
            "jobs": list(JOBS),
            "schedule": SCHEDULE,
            "environments": list(ENVIRONMENTS),
            "livePaused": LIVE_ALERTS_PAUSED,
            "liveUnpause": (
                "Set LIVE_ALERTS_PAUSED = False in dashboards/alerts.py, run python dashboards/build.py, "
                "apply, and verify the live rules are unpaused. Set it True again and apply to re-pause."
            ),
            "holidays": (
                "Market holidays are not muted. Each job still runs on a weekday holiday "
                "and emits a successful run event after skipping the closed session, so a missed "
                "holiday run still pages."
            ),
            "watchHours": (
                "watch is scheduled every 5 minutes from 09:00 to 15:55 America/New_York, not "
                "09:30-16:00. Closed-session runs still emit status=ok."
            ),
        },
    }


def write(out: Path | None = None) -> Path:
    path = (out or Path(__file__).parent) / "alerts.json"
    path.write_text(json.dumps(bundle(), indent=1) + "\n")
    return path


def ntfy_webhook_url(topic_url: str) -> str:
    parsed = urlparse(topic_url.strip())
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.setdefault("template", "grafana")
    return urlunparse(parsed._replace(query=urlencode(query)))


def _looks_like_ntfy(point: dict) -> bool:
    name = str(point.get("name") or "").strip().lower()
    if name in {CONTACT_POINT, "ntfy", "naip ntfy"} or "ntfy" in name:
        return True
    settings = point.get("settings") or {}
    url = str(settings.get("url") or "").lower()
    return point.get("type") == "webhook" and "ntfy" in url


class Grafana:
    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.token = token

    def request(self, method: str, path: str, body: Any = None, *, ok: tuple[int, ...] = (200, 201, 202, 204),
                allow_404: bool = False) -> Any:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            f"{self.url}{path}", data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                     "Accept": "application/json", "X-Disable-Provenance": "true"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            if allow_404 and exc.code == 404:
                return None
            if exc.code in ok:
                raw = exc.read()
                return json.loads(raw) if raw else None
            raise RuntimeError(f"Grafana {method} {path} failed: HTTP {exc.code}") from None


def find_contact_point(points: list[dict]) -> dict | None:
    named = [p for p in points if str(p.get("name") or "").strip().lower() == CONTACT_POINT]
    if named:
        return named[0]
    ntfy = [p for p in points if _looks_like_ntfy(p)]
    return ntfy[0] if ntfy else None


def ensure_contact_point(api: Grafana) -> str:
    existing = find_contact_point(api.request("GET", "/api/v1/provisioning/contact-points") or [])
    if existing:
        return str(existing["name"])
    topic = os.environ.get(NTFY_URL_ENV, "").strip()
    if not topic:
        raise RuntimeError(
            f"no Grafana ntfy contact point found; set {NTFY_URL_ENV} (and optionally {NTFY_TOKEN_ENV}) "
            "to create one. Values are never printed.")
    settings: dict[str, str] = {"url": ntfy_webhook_url(topic), "httpMethod": "POST"}
    token = os.environ.get(NTFY_TOKEN_ENV, "").strip()
    if token:
        settings["authorization_scheme"] = "Bearer"
        settings["authorization_credentials"] = token
    created = api.request("POST", "/api/v1/provisioning/contact-points", {
        "name": CONTACT_POINT, "type": "webhook", "disableResolveMessage": False, "settings": settings,
    })
    return str((created or {}).get("name") or CONTACT_POINT)


def ensure_folder(api: Grafana) -> None:
    if api.request("GET", f"/api/folders/{FOLDER_UID}", allow_404=True) is None:
        api.request("POST", "/api/folders", {"uid": FOLDER_UID, "title": FOLDER_TITLE})


def upsert_mute(api: Grafana, timing: dict) -> None:
    name = timing["name"]
    if api.request("GET", f"/api/v1/provisioning/mute-timings/{name}", allow_404=True) is None:
        api.request("POST", "/api/v1/provisioning/mute-timings", timing)
    else:
        api.request("PUT", f"/api/v1/provisioning/mute-timings/{name}", timing)


def upsert_rule(api: Grafana, rule: dict, receiver: str) -> None:
    body = dict(rule)
    settings = dict(body.get("notification_settings") or {})
    settings["receiver"] = receiver
    body["notification_settings"] = settings
    uid = body["uid"]
    if api.request("GET", f"/api/v1/provisioning/alert-rules/{uid}", allow_404=True) is None:
        api.request("POST", "/api/v1/provisioning/alert-rules", body)
    else:
        api.request("PUT", f"/api/v1/provisioning/alert-rules/{uid}", body)


def merge_policy(tree: dict, receiver: str) -> dict:
    merged = dict(tree or {})
    routes = [r for r in (merged.get("routes") or []) if not _is_our_route(r)]
    routes.extend(policy_route(receiver, environment) for environment in ENVIRONMENTS)
    merged["routes"] = routes
    return merged


def _is_our_route(route: dict) -> bool:
    matchers = route.get("object_matchers") or []
    got = {tuple(m) for m in matchers if isinstance(m, (list, tuple)) and len(m) == 3}
    return any({("workload", "=", WORKLOAD), ("environment", "=", environment)} <= got
               for environment in ENVIRONMENTS)


def apply(url: str | None = None, token: str | None = None) -> str:
    api = Grafana(url or os.environ["GRAFANA_URL"], token or os.environ["GRAFANA_SA_TOKEN"])
    receiver = ensure_contact_point(api)
    ensure_folder(api)
    for timing in mute_timings():
        upsert_mute(api, timing)
    for rule in rules():
        upsert_rule(api, rule, receiver)
    tree = api.request("GET", "/api/v1/provisioning/policies") or {}
    api.request("PUT", "/api/v1/provisioning/policies", merge_policy(tree, receiver))
    print("alerts", receiver, FOLDER_UID, RULE_GROUP)
    return receiver
