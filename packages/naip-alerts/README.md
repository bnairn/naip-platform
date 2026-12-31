# naip-alerts

Pages and a dead-man's-switch heartbeat for Nairn AI Projects. No required dependencies: delivery is
stdlib `urllib.request`. Message text stays off the wire unless you opt in (`content_free` defaults on).

```bash
uv add "naip-alerts>=0.3.0,<0.4"
```

## Two lines

```python
from naip.alerts import AlertManager, HeartbeatClient, Severity

alerts = AlertManager.from_env()
alerts.send("disk", title="Disk almost full", severity=Severity.WARNING)

with HeartbeatClient.from_env().track():   # no-op until NAIP_HEARTBEAT_URL is set
    run_nightly()
```

With no channel configured, `send` writes one line to stderr. A title is an operational label (a job
name, a threshold). Put prompts, model output and user data nowhere in the alert.

When naip-obs is installed and events are on, each `send` also emits one content-free `alert` event
(or a `kill` event if the alert is tagged `kill-switch`) for the Grafana dashboards. The event carries
the key, severity, status and tags, never the title or the message.

## ntfy

`NAIP_ALERT_NTFY_URL` is the topic URL (`https://ntfy.sh/naip-ops`). `NAIP_ALERT_NTFY_TOKEN` is an
optional bearer token. Priority is INFO 3, WARNING 4, CRITICAL 5.

```python
from naip.alerts import NtfyChannel

NtfyChannel("https://ntfy.example", topic="ops", token="tk_...")
NtfyChannel(base_url="https://ntfy.example", topic="ops", auth=("user", "password"))
```

Tap-to-open and action buttons use ntfy's `Click` and `Actions` headers. Pass them on the channel, on
the alert, or in `metadata` (`click` / `actions`). A per-alert value wins over the channel default.
They are omitted when `content_free` is on, the same as the message and metadata. Values with CR or
LF are rejected.

```python
alerts.send("presence", title="N68TP up at KPAE", content_free=False,
            click="https://globe.example/?icao=a835af",
            actions="view, Track, https://globe.example/?icao=a835af")
NtfyChannel("https://ntfy.example/ops", click="https://status.example")
```

`auth_headers()` returns the Authorization header. `post(body, headers)` sends a request with that
auth applied, for a subclass that still builds its own ntfy headers.

`NAIP_ALERT_SLACK_WEBHOOK` posts a header, a context line and, only when `content_free=False`, a
section. Slack `<` / `>` / `&` in that section are escaped.

## Quiet hours

`NAIP_ALERT_QUIET_HOURS=22-7` (or `22:00-07:00`) and `NAIP_ALERT_TZ=America/Los_Angeles`. The window
wraps past midnight. Start is inclusive, end is exclusive. Non-critical alerts are suppressed.
Critical alerts still page (`allow_critical=True`), and they still honour the cooldown so a retry
loop cannot buzz every few seconds.

```python
from datetime import timedelta
from naip.alerts import AlertManager, QuietHours

alerts = AlertManager(
    [ntfy],
    quiet_hours=QuietHours(22, 7, "America/Los_Angeles"),
    cooldown=timedelta(hours=6),          # default; pass cooldown= on one send to override
)
```

A suppressed send records `reason="quiet_hours"` or `reason="cooldown"` and a `suppressed_count`.
The next delivery after the window carries how many were held.

## JSONL history

Container logs disappear with the container. `NAIP_ALERT_HISTORY_PATH` is an append-only JSONL file.
A new process that opens the same path sees the old rows, and the cooldown is rebuilt from them.

```python
from naip.alerts import JsonlHistoryStore

rows = JsonlHistoryStore("/var/lib/naip/alerts.jsonl").recent(limit=20, key="disk")
```

`recent(since=...)` takes a datetime. Content-free rows store an empty message and no metadata.

## Heartbeats

`NAIP_HEARTBEAT_URL` is the success URL.

| URL | start | ok | fail |
|---|---|---|---|
| Healthchecks.io, or any ping URL whose path ends in a UUID | `GET /start` | `GET` | `POST /fail` |
| Better Stack / Better Uptime | skipped (a success ping would hide a hung job) | `GET` | `POST /fail` |
| Anything else | `POST {"status":"start"}` | `POST {"status":"ok"}` | `POST {"status":"fail","error":...}` |

```python
from naip.alerts import HeartbeatClient

beat = HeartbeatClient.from_env()

@beat.track()
def nightly():
    ...

beat.ping_start()
beat.ping_ok()
beat.ping_fail(exc)   # or a short string
```

If the endpoint is down, `track` logs a warning, returns a `HeartbeatResult(ok=False)`, and does not
raise. The job's own exception still propagates. Unset URL: every ping is `skipped=True, ok=True`.

## Environment

| Env | Meaning |
|---|---|
| `NAIP_ALERT_NTFY_URL` | ntfy topic URL |
| `NAIP_ALERT_NTFY_TOKEN` | bearer token for ntfy |
| `NAIP_ALERT_SLACK_WEBHOOK` | Slack incoming webhook |
| `NAIP_ALERT_HISTORY_PATH` | JSONL file; memory when unset |
| `NAIP_ALERT_QUIET_HOURS` | `22-7` or `22:00-07:00` |
| `NAIP_ALERT_TZ` | IANA name, default `UTC` |
| `NAIP_HEARTBEAT_URL` | success URL; unset disables heartbeats |
| `NAIP_SERVICE` / `NAIP_WORKLOAD` | default `service` on each alert |
