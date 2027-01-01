"""Grafana dashboards for naip health and cost, as code.

Builds three dashboards from naip-obs events in Grafana Cloud Logs (Loki):
  naip-ecosystem - one screen: runs, failures by component, last successful run per job,
                   LLM spend, kill-switch and alert events
  naip-overview  - all workloads: cost, runs, failures, requests, latency
  naip-workload  - one workload: cost by model/purpose, jobs, LLM latency, routes, recent runs/errors
                   with links to the full trace in Langfuse

    python dashboards/build.py            # writes dashboards/*.json and dashboards/alerts.json
    python dashboards/build.py --apply    # also uploads (needs GRAFANA_URL and GRAFANA_SA_TOKEN)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

try:
    from dashboards import alerts
except ImportError:  # `python3 dashboards/build.py` puts dashboards/ on sys.path, not the repo root
    import alerts

DS = {"type": "loki", "uid": "grafanacloud-logs"}
SEL = '{service_namespace="naip"}'
# Event `workload` labels. companion/Ari emits `ari`; the twin emits `n886b-twin`.
WORKLOADS = ["ari", "chief-of-staff", "workgraph", "n886b-twin", "naip-invest", "naip-control", "swon"]
LANGFUSE_TRACE = "https://us.cloud.langfuse.com/project/cmxhsrohv0236ad0e8qdstu9m/traces/${__value.raw}"
WL_LINK = "/d/naip-workload/naip3a-workload-detail?var-workload=${__field.labels.workload}&${__url_time_range}"
FIXED_COSTS = (
    "**Not included above (fixed monthly):** Ari's VPS $12 + backups $2.40 (Vultr); Cloud Run, "
    "Cloud Scheduler and Secret Manager for the Chief of Staff and workgraph (Google Cloud billing, "
    "typically a few dollars); Langfuse and Grafana Cloud on free tiers.\n\n"
    "Grafana's free tier keeps 14 days. For 30 days of LLM cost per trace, use "
    "[Langfuse](https://us.cloud.langfuse.com)."
)


def ev(event: str, extra: str = "", wl: str = '| workload=~"$workload"') -> str:
    return f'{SEL} | event="{event}" {wl} {extra}'.strip()


def unwrap(event: str, field: str, extra: str = "") -> str:
    return f'{ev(event, extra)} | unwrap {field} | __error__=""'


class B:
    """Panel builder that lays panels out on a 24-wide grid."""

    def __init__(self) -> None:
        self.panels: list[dict] = []
        self.x = self.y = self.row_h = 0
        self.id = 1

    def _place(self, w: int, h: int) -> dict:
        if self.x + w > 24:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        pos = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.row_h = max(self.row_h, h)
        return pos

    def row(self, title: str) -> None:
        if self.x:
            self.x, self.y, self.row_h = 0, self.y + self.row_h, 0
        self.panels.append({"type": "row", "title": title, "id": self.id, "collapsed": False,
                            "gridPos": {"x": 0, "y": self.y, "w": 24, "h": 1}, "panels": []})
        self.id += 1
        self.y += 1

    def add(self, ptype: str, title: str, targets: list[dict], w: int, h: int, *, unit: str | None = None,
            decimals: int | None = None, options: dict | None = None, overrides: list | None = None,
            thresholds: list | None = None, links: list | None = None, transformations: list | None = None,
            description: str | None = None, extra_defaults: dict | None = None) -> None:
        defaults: dict = {}
        if unit:
            defaults["unit"] = unit
        if decimals is not None:
            defaults["decimals"] = decimals
        if thresholds:
            defaults["thresholds"] = {"mode": "absolute", "steps": thresholds}
            defaults["color"] = {"mode": "thresholds"}
        if links:
            defaults["links"] = links
        defaults.update(extra_defaults or {})
        for i, t in enumerate(targets):
            t.setdefault("refId", chr(65 + i))
            t["datasource"] = DS
        p = {"type": ptype, "title": title, "id": self.id, "gridPos": self._place(w, h), "datasource": DS,
             "targets": targets, "fieldConfig": {"defaults": defaults, "overrides": overrides or []},
             "options": options or {}}
        if transformations:
            p["transformations"] = transformations
        if description:
            p["description"] = description
        self.id += 1
        self.panels.append(p)

    def text(self, title: str, md: str, w: int, h: int) -> None:
        self.panels.append({"type": "text", "title": title, "id": self.id, "gridPos": self._place(w, h),
                            "options": {"mode": "markdown", "content": md}})
        self.id += 1


def instant(expr: str, legend: str = "") -> dict:
    return {"expr": expr, "queryType": "instant", "legendFormat": legend}


def ranged(expr: str, legend: str = "") -> dict:
    return {"expr": expr, "queryType": "range", "legendFormat": legend}


def logs(expr: str, max_lines: int = 200) -> dict:
    return {"expr": expr, "queryType": "range", "maxLines": max_lines}


STAT = {"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "colorMode": "value",
        "graphMode": "none", "textMode": "value"}
BAR = {"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "orientation": "horizontal",
       "displayMode": "basic", "showUnfilled": True, "valueMode": "color", "namePlacement": "left"}
TS = {"legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"]},
      "tooltip": {"mode": "multi", "sort": "desc"}}
GREEN_RED = [{"color": "green", "value": None}, {"color": "red", "value": 1}]
BLUE = [{"color": "blue", "value": None}]


def event_table(expr: str, columns: list[str], langfuse: bool = True) -> tuple[list, list]:
    """Logs query shown as a table of selected event fields; trace_id links to Langfuse."""
    transformations = [
        {"id": "extractFields", "options": {"source": "labels", "replace": False, "keepTime": True}},
        {"id": "filterFieldsByName", "options": {"include": {"names": ["Time", *columns]}}},
        {"id": "organize", "options": {"indexByName": {n: i for i, n in enumerate(["Time", *columns])}}},
    ]
    overrides = []
    if langfuse and "trace_id" in columns:
        overrides.append({"matcher": {"id": "byName", "options": "trace_id"}, "properties": [
            {"id": "links", "value": [{"title": "Open trace in Langfuse", "url": LANGFUSE_TRACE,
                                        "targetBlank": True}]},
            {"id": "displayName", "value": "trace (Langfuse)"}]})
    return transformations, overrides


def workload_var(multi: bool) -> dict:
    v = {"name": "workload", "label": "Workload", "type": "custom", "query": ",".join(WORKLOADS),
         "options": [{"text": w, "value": w, "selected": False} for w in WORKLOADS], "multi": multi,
         "includeAll": multi}
    if multi:
        v["allValue"] = "|".join(WORKLOADS)
        v["current"] = {"text": "All", "value": "$__all"}
    else:
        v["current"] = {"text": WORKLOADS[0], "value": WORKLOADS[0]}
    return v


def stale_hours_var() -> dict:
    opts = ["6", "12", "26", "48", "168"]
    return {"name": "stale_hours", "label": "Stale after (hours)", "type": "custom",
            "query": ",".join(opts),
            "options": [{"text": o, "value": o, "selected": o == "26"} for o in opts],
            "current": {"text": "26", "value": "26"}, "multi": False, "includeAll": False}


def dashboard(uid: str, title: str, b: B, multi: bool, links: list | None = None,
              extra_vars: list | None = None) -> dict:
    variables = [workload_var(multi), *(extra_vars or [])]
    return {"uid": uid, "title": title, "tags": ["naip"], "timezone": "browser", "schemaVersion": 39,
            "time": {"from": "now-7d", "to": "now"}, "refresh": "5m", "editable": True,
            "templating": {"list": variables}, "panels": b.panels, "links": links or []}


def last_success_table() -> tuple[list, list]:
    """Successful runs grouped to the latest Time per workload and job name."""
    transformations = [
        {"id": "extractFields", "options": {"source": "labels", "replace": False, "keepTime": True}},
        {"id": "filterFieldsByName",
         "options": {"include": {"names": ["Time", "workload", "component", "name", "duration_s"]}}},
        {"id": "groupBy", "options": {"fields": {
            "workload": {"aggregations": [], "operation": "groupby"},
            "name": {"aggregations": [], "operation": "groupby"},
            "Time": {"aggregations": ["max"], "operation": "aggregate"},
            "component": {"aggregations": ["lastNotNull"], "operation": "aggregate"},
            "duration_s": {"aggregations": ["lastNotNull"], "operation": "aggregate"},
        }}},
        {"id": "organize", "options": {"indexByName": {
            "workload": 0, "name": 1, "component (lastNotNull)": 2,
            "Time (max)": 3, "duration_s (lastNotNull)": 4}}},
    ]
    overrides = [
        {"matcher": {"id": "byName", "options": "Time (max)"},
         "properties": [{"id": "unit", "value": "dateTimeFromNow"},
                        {"id": "displayName", "value": "Last success"}]},
        {"matcher": {"id": "byName", "options": "duration_s (lastNotNull)"},
         "properties": [{"id": "unit", "value": "s"}, {"id": "displayName", "value": "Duration"}]},
        {"matcher": {"id": "byName", "options": "component (lastNotNull)"},
         "properties": [{"id": "displayName", "value": "component"}]},
    ]
    return transformations, overrides


def ecosystem() -> dict:
    """One-screen view of every NAIP workload."""
    b = B()
    b.row("Ecosystem ($__range)")
    b.add("stat", "Job runs", [instant(f'sum(count_over_time({ev("run")} [$__range]))')], 4, 4,
          unit="short", options=STAT, thresholds=BLUE)
    b.add("stat", "Failed runs", [instant(
        f'sum(count_over_time({ev("run", "| status=" + chr(34) + "error" + chr(34))} [$__range])) or vector(0)')],
          4, 4, unit="short", options=STAT, thresholds=GREEN_RED)
    b.add("stat", "LLM spend", [instant(f'sum(sum_over_time({unwrap("llm", "cost_usd")} [$__range]))')],
          4, 4, unit="currencyUSD", decimals=2, options=STAT, thresholds=BLUE)
    b.add("stat", "Errors", [instant(
        f'sum(count_over_time({SEL} | workload=~"$workload" | status="error" [$__range])) or vector(0)')],
          4, 4, unit="short", options=STAT, thresholds=GREEN_RED)
    b.add("stat", "Kill-switch events", [instant(
        f'sum(count_over_time({ev("kill")} [$__range])) or vector(0)')],
          4, 4, unit="short", options=STAT, thresholds=GREEN_RED)
    b.add("stat", "Alert events", [instant(
        f'sum(count_over_time({ev("alert")} [$__range])) or vector(0)')],
          4, 4, unit="short", options=STAT, thresholds=GREEN_RED)

    b.row("Runs, spend, failures")
    b.add("bargauge", "Runs per workload", [instant(
        f'sum by (workload) (count_over_time({ev("run")} [$__range]))', "{{workload}}")],
          8, 8, unit="short", options=BAR, thresholds=BLUE)
    b.add("bargauge", "LLM spend per workload", [instant(
        f'sum by (workload) (sum_over_time({unwrap("llm", "cost_usd")} [$__range]))', "{{workload}}")],
          8, 8, unit="currencyUSD", decimals=2, options=BAR, thresholds=BLUE)
    b.add("bargauge", "Failures and errors by component", [instant(
        f'sum by (component) (count_over_time({SEL} | workload=~"$workload" | status="error" [$__range]))',
        "{{component}}")], 8, 8, unit="short", options=BAR, thresholds=GREEN_RED)

    b.row("Last successful run per job (stale = red)")
    tr, ov = last_success_table()
    b.add("table", "Last successful run per job",
          [logs(f'{ev("run", "| status=" + chr(34) + "ok" + chr(34))}', max_lines=2000)],
          12, 10, options={"showHeader": True, "sortBy": [{"displayName": "Last success", "desc": False}]},
          transformations=tr, overrides=ov,
          description="Latest successful `run` per workload and job name. Oldest first.")
    b.add("bargauge", "Hours since last successful run", [instant(
        f'(time() - max by (workload, name) (max_over_time({unwrap("run", "ts", "| status=" + chr(34) + "ok" + chr(34))} [14d]))) / 3600',
        "{{workload}} {{name}}")], 12, 10, unit="h", decimals=1, options=BAR,
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 12},
                      {"color": "red", "value": 26}],
          description="Uses the `ts` field on `run` events (naip-obs after this change). Red at 26 hours; "
                      "the Stale after variable drives the jobs panel below.")
    b.add("table", "Jobs with no successful run in $stale_hours hours", [instant(
        f'(sum by (workload, name) (count_over_time({ev("run")} [14d]))) unless '
        f'(sum by (workload, name) (count_over_time({ev("run", "| status=" + chr(34) + "ok" + chr(34))} [${{stale_hours}}h])))',
        "{{workload}} {{name}}")], 24, 6, unit="short",
          options={"showHeader": True},
          thresholds=GREEN_RED,
          description="Jobs that ran in the last 14 days and have no successful run inside the stale window. "
                      "On-demand workloads (the twin) stay listed until the next import.")

    b.row("Kill-switch and alerts")
    b.add("timeseries", "Kill-switch and alert events", [
        ranged(f'sum by (event, status) (count_over_time({ev("kill")} [$__auto]))', "kill {{status}}"),
        ranged(f'sum by (event, status) (count_over_time({ev("alert")} [$__auto]))', "alert {{status}}"),
    ], 12, 8, unit="short", options=TS,
          extra_defaults={"custom": {"drawStyle": "bars", "stacking": {"mode": "normal"}, "fillOpacity": 80}})
    tr, ov = event_table(
        f'{SEL} | workload=~"$workload" | event=~"alert|kill"',
        ["workload", "component", "event", "name", "kind", "severity", "status", "tags"],
        langfuse=False)
    b.add("table", "Recent kill-switch and alert events",
          [logs(f'{SEL} | workload=~"$workload" | event=~"alert|kill"')],
          12, 8, options={"showHeader": True, "sortBy": [{"displayName": "Time", "desc": True}]},
          transformations=tr, overrides=ov,
          description="Content-free: key, severity, status and tags. Titles and message bodies are not on the events.")
    b.text("Notes",
           "Workloads on this board: companion/Ari (`ari`), chief-of-staff, workgraph, n886b-digital-twin "
           "(`n886b-twin`), naip-invest, naip-control, swon. LLM spend sums `cost_usd` on `llm` events. "
           "Kill-switch events appear when an app emits `kill`, or when naip-alerts pages with the "
           "`kill-switch` tag and naip-obs events are on. Grafana's free tier keeps 14 days.",
           24, 3)
    return dashboard("naip-ecosystem", "naip: ecosystem", b, multi=True,
                     extra_vars=[stale_hours_var()],
                     links=[{"title": "Overview", "type": "link", "url": "/d/naip-overview/naip3a-overview",
                             "keepTime": True},
                            {"title": "Workload detail", "type": "link",
                             "url": "/d/naip-workload/naip3a-workload-detail", "keepTime": True}])


def overview() -> dict:
    b = B()
    b.row("All workloads ($__range)")
    wl_link = [{"title": "Open ${__field.labels.workload}", "url": WL_LINK}]
    b.add("stat", "LLM cost", [instant(f'sum(sum_over_time({unwrap("llm", "cost_usd")} [$__range]))')],
          4, 4, unit="currencyUSD", decimals=2, options=STAT, thresholds=BLUE)
    b.add("stat", "LLM calls", [instant(f'sum(count_over_time({ev("llm")} [$__range]))')], 4, 4,
          unit="short", options=STAT, thresholds=BLUE)
    b.add("stat", "Job runs", [instant(f'sum(count_over_time({ev("run")} [$__range]))')], 4, 4,
          unit="short", options=STAT, thresholds=BLUE)
    b.add("stat", "Failed runs", [instant(
        f'sum(count_over_time({ev("run", chr(124) + " status=" + chr(34) + "error" + chr(34))} [$__range])) or vector(0)')],
          4, 4, unit="short", options=STAT, thresholds=GREEN_RED)
    b.add("stat", "Run success", [instant(
        f'100 * sum(count_over_time({ev("run", "| status=" + chr(34) + "ok" + chr(34))} [$__range])) '
        f'/ sum(count_over_time({ev("run")} [$__range]))')], 4, 4, unit="percent", decimals=1, options=STAT,
          thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 95},
                      {"color": "green", "value": 99}])
    b.add("stat", "Request errors (5xx)", [instant(
        f'sum(count_over_time({ev("http", "| status_code >= 500")} [$__range])) or vector(0)')], 4, 4,
          unit="short", options=STAT, thresholds=GREEN_RED)

    b.row("Uptime (share of probes ok: every 5 minutes from the agents VM, plus GitHub's backstop)")
    b.add("bargauge", "Availability by endpoint", [instant(
        f'100 * sum by (target) (count_over_time({ev("uptime", "| status=" + chr(34) + "ok" + chr(34))} [$__range])) '
        f'/ sum by (target) (count_over_time({ev("uptime")} [$__range]))', "{{target}}")], 12, 6, unit="percent",
          decimals=2, options=BAR, thresholds=[{"color": "red", "value": None}, {"color": "orange", "value": 99},
                                               {"color": "green", "value": 99.9}])
    b.add("timeseries", "Response time by endpoint", [ranged(
        f'max_over_time({unwrap("uptime", "duration_s")} [$__auto]) by (target)', "{{target}}")], 12, 6,
          unit="s", options=TS)

    b.row("By workload (click a bar to drill in)")
    b.add("bargauge", "LLM cost by workload", [instant(
        f'sum by (workload) (sum_over_time({unwrap("llm", "cost_usd")} [$__range]))', "{{workload}}")],
          8, 7, unit="currencyUSD", decimals=2, options=BAR, thresholds=BLUE, links=wl_link)
    b.add("bargauge", "Failed runs by workload", [instant(
        f'sum by (workload) (count_over_time({ev("run", "| status=" + chr(34) + "error" + chr(34))} [$__range]))',
        "{{workload}}")], 8, 7, unit="short", options=BAR, thresholds=GREEN_RED, links=wl_link)
    b.add("bargauge", "Request p95 latency by workload", [instant(
        f'quantile_over_time(0.95, {unwrap("http", "duration_s")} [$__range]) by (workload)', "{{workload}}")],
          8, 7, unit="s", decimals=2, options=BAR,
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 2},
                      {"color": "red", "value": 5}], links=wl_link)

    b.row("Over time")
    b.add("timeseries", "LLM cost per workload", [ranged(
        f'sum by (workload) (sum_over_time({unwrap("llm", "cost_usd")} [$__auto]))', "{{workload}}")],
          12, 8, unit="currencyUSD", decimals=2, options=TS,
          extra_defaults={"custom": {"drawStyle": "bars", "stacking": {"mode": "normal"}, "fillOpacity": 80}})
    b.add("timeseries", "Job runs by workload and status", [ranged(
        f'sum by (workload, status) (count_over_time({ev("run")} [$__auto]))', "{{workload}} {{status}}")],
          12, 8, unit="short", options=TS,
          extra_defaults={"custom": {"drawStyle": "bars", "stacking": {"mode": "normal"}, "fillOpacity": 80}},
          overrides=[{"matcher": {"id": "byRegexp", "options": ".*error"},
                      "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": "red"}}]}])
    b.add("timeseries", "Request p95 latency", [ranged(
        f'quantile_over_time(0.95, {unwrap("http", "duration_s")} [$__auto]) by (workload)', "{{workload}}")],
          12, 8, unit="s", options=TS)
    b.add("timeseries", "Requests per workload", [ranged(
        f'sum by (workload) (count_over_time({ev("http")} [$__auto]))', "{{workload}}")], 12, 8,
          unit="short", options=TS)

    b.row("Failures")
    tr, ov = event_table(f'{SEL} | workload=~"$workload" | status="error"',
                         ["workload", "component", "event", "name", "error_type", "status_code", "route",
                          "duration_s", "trace_id"])
    b.add("table", "Recent failures (all events)", [logs(f'{SEL} | workload=~"$workload" | status="error"')],
          24, 9, options={"showHeader": True, "sortBy": [{"displayName": "Time", "desc": True}]},
          transformations=tr, overrides=ov)
    b.text("Fixed costs", FIXED_COSTS, 24, 3)
    return dashboard("naip-overview", "naip: overview", b, multi=True,
                     links=[{"title": "Ecosystem", "type": "link", "url": "/d/naip-ecosystem/naip3a-ecosystem",
                             "keepTime": True},
                            {"title": "Workload detail", "type": "link", "url": "/d/naip-workload/naip3a-workload-detail",
                             "keepTime": True}])


def workload() -> dict:
    b = B()
    b.row("$workload ($__range)")
    for title, expr, unit, dec, thr in [
        ("LLM cost", f'sum(sum_over_time({unwrap("llm", "cost_usd")} [$__range]))', "currencyUSD", 2, BLUE),
        ("LLM calls", f'sum(count_over_time({ev("llm")} [$__range]))', "short", None, BLUE),
        ("Tokens in", f'sum(sum_over_time({unwrap("llm", "tokens_in")} [$__range]))', "short", None, BLUE),
        ("Tokens out", f'sum(sum_over_time({unwrap("llm", "tokens_out")} [$__range]))', "short", None, BLUE),
        ("Job runs", f'sum(count_over_time({ev("run")} [$__range]))', "short", None, BLUE),
        ("Failed runs", (f'sum(count_over_time({ev("run", "| status=" + chr(34) + "error" + chr(34))} [$__range])) '
                         "or vector(0)"), "short", None, GREEN_RED),
    ]:
        b.add("stat", title, [instant(expr)], 4, 4, unit=unit, decimals=dec, options=STAT, thresholds=thr)

    b.row("Cost")
    b.add("timeseries", "LLM cost by model", [ranged(
        f'sum by (model) (sum_over_time({unwrap("llm", "cost_usd")} [$__auto]))', "{{model}}")], 12, 8,
          unit="currencyUSD", decimals=3, options=TS,
          extra_defaults={"custom": {"drawStyle": "bars", "stacking": {"mode": "normal"}, "fillOpacity": 80}})
    b.add("bargauge", "LLM cost by purpose (top 15)", [instant(
        f'topk(15, sum by (purpose) (sum_over_time({unwrap("llm", "cost_usd")} [$__range])))', "{{purpose}}")],
          12, 8, unit="currencyUSD", decimals=3, options=BAR, thresholds=BLUE)

    b.row("Jobs")
    b.add("bargauge", "Runs by job", [instant(
        f'sum by (name) (count_over_time({ev("run")} [$__range]))', "{{name}}")], 8, 8, unit="short",
          options=BAR, thresholds=BLUE)
    b.add("bargauge", "Failures by job", [instant(
        f'sum by (name) (count_over_time({ev("run", "| status=" + chr(34) + "error" + chr(34))} [$__range]))',
        "{{name}}")], 8, 8, unit="short", options=BAR, thresholds=GREEN_RED)
    b.add("bargauge", "Average duration by job", [instant(
        f'avg_over_time({unwrap("run", "duration_s")} [$__range]) by (name)', "{{name}}")], 8, 8, unit="s",
          decimals=1, options=BAR, thresholds=BLUE)
    b.add("timeseries", "Job duration (max per interval)", [ranged(
        f'max_over_time({unwrap("run", "duration_s")} [$__auto]) by (name)', "{{name}}")], 24, 8, unit="s",
          options=TS)

    b.row("LLM calls")
    b.add("timeseries", "LLM latency p95 by purpose", [ranged(
        f'quantile_over_time(0.95, {unwrap("llm", "duration_s")} [$__auto]) by (purpose)', "{{purpose}}")],
          12, 8, unit="s", options=TS)
    b.add("bargauge", "LLM calls by model", [instant(
        f'sum by (model) (count_over_time({ev("llm")} [$__range]))', "{{model}}")], 12, 8, unit="short",
          options=BAR, thresholds=BLUE)
    tr, ov = event_table(ev("llm"), ["component", "purpose", "model", "status", "duration_s", "tokens_in",
                                    "tokens_out", "cost_usd", "trace_id"])
    b.add("table", "Recent LLM calls", [logs(ev("llm"))], 24, 9,
          options={"showHeader": True, "sortBy": [{"displayName": "Time", "desc": True}]},
          transformations=tr, overrides=ov)

    b.row("Requests (services only)")
    b.add("bargauge", "Requests by route", [instant(
        f'sum by (route) (count_over_time({ev("http")} [$__range]))', "{{route}}")], 8, 8, unit="short",
          options=BAR, thresholds=BLUE)
    b.add("bargauge", "p95 latency by route", [instant(
        f'quantile_over_time(0.95, {unwrap("http", "duration_s")} [$__range]) by (route)', "{{route}}")],
          8, 8, unit="s", decimals=2, options=BAR,
          thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 2},
                      {"color": "red", "value": 5}])
    b.add("bargauge", "Errors by route and status", [instant(
        f'sum by (route, status_code) (count_over_time({ev("http", "| status_code >= 400")} [$__range]))',
        "{{route}} {{status_code}}")], 8, 8, unit="short", options=BAR, thresholds=GREEN_RED)

    b.row("Recent runs and errors")
    tr, ov = event_table(ev("run"), ["component", "name", "status", "error_type", "duration_s", "trace_id"])
    b.add("table", "Recent job runs", [logs(ev("run"))], 12, 10,
          options={"showHeader": True, "sortBy": [{"displayName": "Time", "desc": True}]},
          transformations=tr, overrides=ov)
    tr, ov = event_table(f'{SEL} | workload=~"$workload" | status="error"',
                         ["component", "event", "name", "error_type", "status_code", "route", "trace_id"])
    b.add("table", "Recent errors", [logs(f'{SEL} | workload=~"$workload" | status="error"')], 12, 10,
          options={"showHeader": True, "sortBy": [{"displayName": "Time", "desc": True}]},
          transformations=tr, overrides=ov)
    return dashboard("naip-workload", "naip: workload detail", b, multi=False,
                     links=[{"title": "Ecosystem", "type": "link", "url": "/d/naip-ecosystem/naip3a-ecosystem",
                             "keepTime": True},
                            {"title": "Overview", "type": "link", "url": "/d/naip-overview/naip3a-overview",
                             "keepTime": True}])


def apply_log_line(uid: str, status: object, grafana_url: str, dashboard_path: str) -> str:
    """CI logs get the dashboard UID and status only. A local apply may also print the Grafana URL."""
    line = f"{uid} {status}"
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI") == "true":
        return line
    return f"{line} {grafana_url.rstrip('/')}{dashboard_path}"


def main() -> None:
    out = Path(__file__).parent
    boards = [ecosystem(), overview(), workload()]
    for d in boards:
        (out / f"{d['uid']}.json").write_text(json.dumps(d, indent=1))
    alerts.write(out)
    if "--apply" in sys.argv:
        url, tok = os.environ["GRAFANA_URL"].rstrip("/"), os.environ["GRAFANA_SA_TOKEN"]
        for d in boards:
            body = json.dumps({"dashboard": d, "overwrite": True, "message": "naip-platform dashboards/build.py"})
            req = urllib.request.Request(f"{url}/api/dashboards/db", data=body.encode(), method="POST",
                                         headers={"Authorization": f"Bearer {tok}",
                                                  "Content-Type": "application/json"})
            r = json.loads(urllib.request.urlopen(req, timeout=30).read())
            print(apply_log_line(d["uid"], r.get("status"), url, r.get("url", "")))
        alerts.apply(url, tok)


if __name__ == "__main__":
    main()
