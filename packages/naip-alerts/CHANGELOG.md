# naip-alerts changelog

## 0.3.0 (2026-12-31)
- `AlertManager.send()` emits one content-free `alert` event, or a `kill` event when the alert is tagged
  `kill-switch`, if naip-obs is installed and events are on. The event carries the key, severity, status
  and tags, never the title or the message. naip-obs stays optional: without it, send is unchanged.
- `NtfyChannel` sends ntfy `Click` and `Actions` headers. Set them on the channel, on `Alert.click` /
  `Alert.actions`, on `AlertManager.send(..., click=, actions=)`, or in `metadata["click"]` /
  `metadata["actions"]` (the keys SWON already uses). Per-alert values override the channel defaults.
  Content-free alerts send neither header, from any of those sources (NP-0005). Values with CR or LF
  are rejected. `NtfyChannel.auth_headers()` and `NtfyChannel.post()` are public so an app need not
  read `_auth` or `naip.alerts._http`.

## 0.2.0 (2026-12-15)
- Published to PyPI (NP-0017), with package metadata: README, MIT license, source and changelog links.
- `AlertManager.from_env()` and `HeartbeatClient.from_env()` read every variable through naip-config
  (`naip.config.env_str` and the `names` constants). New dependency: `naip-config>=0.1.0`, whose core is
  standard library only, so naip-alerts still installs no third-party package. No behaviour change: values
  were already stripped and a blank value already counted as unset.

## 0.1.0 (2026-12-13)
- `Alert`, `Severity` (`INFO`, `WARNING`, `CRITICAL`), `DeliveryResult` and `AlertRecord`.
  `content_free` defaults on: channels send the title, severity, service, key and tags, and history
  stores no message or metadata unless the app opts in.
- `NtfyChannel` (topic URL, or base URL + topic, bearer token or basic auth, priority and tags) and
  `SlackWebhookChannel` (text fallback plus blocks). `MemoryChannel`, `ConsoleChannel` and
  `CompositeChannel`: one channel failing does not stop the others. `send` and `send_async`
  (`asyncio.to_thread` over the sync core). HTTP is stdlib `urllib.request`.
- `AlertManager`: per-key cooldown (default 6 hours, overridable per call) with a suppressed count,
  wrap-around `QuietHours` (`allow_critical` default on, so a critical page still fires at night),
  and `Route` by minimum severity or tag.
- `HistoryStore`, `InMemoryHistoryStore` and append-only `JsonlHistoryStore`. `recent(limit, key, since)`
  reads the file back, so a new process sees the old rows and the cooldown survives a restart.
  `AlertManager.from_env()` reads `NAIP_ALERT_NTFY_URL`, `NAIP_ALERT_NTFY_TOKEN`,
  `NAIP_ALERT_SLACK_WEBHOOK`, `NAIP_ALERT_HISTORY_PATH`, `NAIP_ALERT_QUIET_HOURS` and `NAIP_ALERT_TZ`.
- `HeartbeatClient` for Healthchecks.io (`/<uuid>`, `/start`, `/fail`), Better Stack (`/fail`, no start
  ping) and generic webhooks. `track()` is a context manager and a decorator. A dead endpoint logs a
  warning and returns a `HeartbeatResult`; it does not fail the job. `from_env()` reads
  `NAIP_HEARTBEAT_URL` and is a no-op when that is unset.
- No required dependencies.
