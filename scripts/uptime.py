"""Uptime probe for every naip workload, sent to Grafana Cloud as `uptime` events (#14).

The same checks and event shape as `.github/workflows/uptime.yml`, in plain Python (stdlib only) so it
runs from a systemd timer on the always-on naip-agents VM (`deploy/vm/naip-uptime.{service,timer}`).
GitHub's cron runs the workflow a few times a day at best, which is too few probes for H14's 99.5%
judgement; the workflow stays as a backstop. `tests/test_uptime.py` keeps the two check lists equal.

    NAIP_EVENTS_TOKEN=... python3 -I scripts/uptime.py --source vm
    python3 -I scripts/uptime.py --dry-run          # probe and print, send nothing (no token needed)

After a successful push it pings the dead-man heartbeat in `NAIP_HEARTBEAT_URL_UPTIME` with naip-alerts'
`HeartbeatClient`, so a check outside the VM alerts if the probe (or the VM) goes quiet. Unset is a no-op,
and naip-alerts is imported only when the URL is set; everything else is the standard library.

Numbers only: no response body is read or sent. The token and the heartbeat URL are never printed.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

ENDPOINT = "https://otlp-gateway-prod-us-west-0.grafana.net/otlp/v1/logs"
INSTANCE_ID = "1961754"
TIMEOUT_S = 20.0
HEARTBEAT_ENV = "NAIP_HEARTBEAT_URL_UPTIME"


@dataclass(frozen=True)
class Check:
    workload: str
    target: str
    method: str
    url: str
    expect: int


# Keep in step with the `checks=` block in .github/workflows/uptime.yml (a test compares them).
# `workload` is the dashboards' label (dashboards/build.py WORKLOADS). naip-invest's is the paper service, the
# only one a workflow deploys; the twin's is twin-mcp, which scales to zero. swon has no check: it is a poller
# on a VPS with no HTTP endpoint, watched by its own dead-man heartbeat instead.
CHECKS = (
    Check("ari", "ari.nairn.us", "GET", "https://ari.nairn.us/health", 200),
    Check("chief-of-staff", "chief-of-staff service", "GET",
          "https://chief-of-staff-vmln4c22gq-uw.a.run.app/ping", 200),
    Check("workgraph", "workgraph-mcp service", "POST", "https://workgraph-mcp-413074094298.us-west1.run.app/mcp", 401),
    Check("naip-invest", "naip-invest service", "GET", "https://naip-invest-199234669543.us-east1.run.app/ping", 200),
    Check("n886b-twin", "twin-mcp service", "GET", "https://twin-mcp-413074094298.us-west1.run.app/health", 200),
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Record a 3xx as it is, like the workflow's curl (which doesn't follow redirects)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _http_status(req: urllib.request.Request, timeout: float) -> int:
    """HTTP status code of the request; an HTTP error status is a result, not an exception."""
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        exc.close()
        return exc.code


def probe(check: Check, fetch: Callable[[urllib.request.Request, float], int] = _http_status,
          clock: Callable[[], float] = time.monotonic) -> dict[str, str]:
    """One check: `status_code` is "000" when no HTTP answer came back (refused, DNS, timeout)."""
    data = b"" if check.method == "POST" else None
    req = urllib.request.Request(check.url, data=data, method=check.method,
                                 headers={"User-Agent": "naip-uptime-check"})
    start = clock()
    try:
        code = f"{fetch(req, TIMEOUT_S):03d}"
    except (OSError, ValueError, http.client.HTTPException):  # URLError, timeouts and connection errors are OSErrors
        code = "000"
    secs = min(max(clock() - start, 0.0), TIMEOUT_S)
    return {"workload": check.workload, "target": check.target, "status_code": code,
            "status": "ok" if code == f"{check.expect:03d}" else "error", "duration_s": f"{secs:.6f}"}


def record(result: dict[str, str], source: str, now_ns: int) -> dict:
    """One OTLP log record, with the attributes the workflow sends plus `source`."""
    attrs = {"event": "uptime", "workload": result["workload"], "component": "uptime-check",
             "target": result["target"], "status": result["status"], "status_code": result["status_code"],
             "duration_s": result["duration_s"], "environment": "production", "source": source}
    return {"timeUnixNano": str(now_ns), "severityText": "INFO", "body": {"stringValue": "uptime"},
            "attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()]}


def payload(records: list[dict]) -> dict:
    resource = {"service.name": "uptime-check", "service.namespace": "naip", "deployment.environment": "production"}
    return {"resourceLogs": [{
        "resource": {"attributes": [{"key": k, "value": {"stringValue": v}} for k, v in resource.items()]},
        "scopeLogs": [{"logRecords": records}],
    }]}


def push(body: dict, token: str, fetch: Callable[[urllib.request.Request, float], int] = _http_status,
         endpoint: str = ENDPOINT, instance_id: str = INSTANCE_ID) -> int:
    """POST the events to Grafana Cloud's OTLP logs gateway; returns the HTTP status ("000" -> 0)."""
    auth = base64.b64encode(f"{instance_id}:{token}".encode()).decode()
    req = urllib.request.Request(endpoint, data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"})
    try:
        return fetch(req, 30.0)
    except (OSError, ValueError, http.client.HTTPException):
        return 0


def heartbeat() -> str:
    """Ping the dead-man check as a success. Never raises and never prints the URL (anyone holding it can ping).

    Returns "unset", "ok", "failed", "error" or "no naip-alerts". A ping that doesn't arrive is what the check
    alerts on, so a missing package or a dead endpoint only needs a line on stderr here.
    """
    url = os.environ.get(HEARTBEAT_ENV, "").strip()
    if not url:
        return "unset"
    try:
        from naip.alerts import HeartbeatClient
    except ImportError:
        print(f"{HEARTBEAT_ENV} is set but naip-alerts isn't installed; not pinged", file=sys.stderr)
        return "no naip-alerts"
    try:
        result = HeartbeatClient(url, timeout=10.0).ping_ok()
    except Exception as exc:  # noqa: BLE001 - a bad URL or a client bug must not fail the probe
        print(f"heartbeat: {type(exc).__name__}", file=sys.stderr)
        return "error"
    return "ok" if result.ok else "failed"


def main(argv: list[str] | None = None, fetch: Callable[[urllib.request.Request, float], int] = _http_status,
         beat: Callable[[], str] = heartbeat) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", default="vm", help='value of the events\' "source" attribute (default: vm)')
    ap.add_argument("--dry-run", action="store_true", help="probe and print; send nothing")
    args = ap.parse_args(argv)

    token = os.environ.get("NAIP_EVENTS_TOKEN", "")
    if not token and not args.dry_run:
        print("NAIP_EVENTS_TOKEN is not set; nothing sent (use --dry-run to probe without it)", file=sys.stderr)
        return 2
    records = []
    for check in CHECKS:
        result = probe(check, fetch)
        print(f"{check.target}: {result['status_code']} in {result['duration_s']}s ({result['status']})")
        records.append(record(result, args.source, time.time_ns()))
    if args.dry_run:
        return 0
    code = push(payload(records), token, fetch)
    print(f"Grafana push: {code:03d}")
    if not 200 <= code < 300:
        return 1
    # Only a run whose events reached Grafana pings, so a probe that can't push goes as quiet as a stopped VM.
    print(f"Heartbeat: {beat()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
