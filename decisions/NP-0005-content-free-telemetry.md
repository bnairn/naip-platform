# NP-0005: Telemetry carries no prompts, output or user data by default

**Status:** Accepted. **Date:** 2026-12-10 (7443dae, naip-obs 0.1.0); extended by 75d3372 (events, 2026-12-11),
e578ac0 (ASGI middleware, 2026-12-11) and 938ccf6 (naip-alerts `content_free`, 2026-12-12).

**Context.** The apps handle Bryan's work email, calendar and Slack (chief-of-staff) and personal conversations
(Ari, in companion). Traces go to Langfuse and events to Grafana Cloud, both third-party services.

**Decision.**
- naip-obs attaches prompt and response text to spans only when `NAIP_CAPTURE_PAYLOADS=true`; otherwise spans
  carry names, counts, models, tokens, cost, latency and status.
- Events (`run`, `llm`, `tool`, `http`) carry only names, statuses, durations, models, token counts and cost.
- `http` events carry the matched route template, never the concrete path; unmatched paths are reported as
  `other`; the request body is never read.
- naip-alerts defaults `content_free` on: the alert message is neither sent nor written to history.
- naip-evals has a `NoPayloadLeakage` check for apps to assert this in CI.

**Reason.** In the code: events are "safe to send from every app, Ari included" (`naip/obs/events.py`); the
route template keeps "IDs and other personal values" out of events (`naip/obs/asgi.py`); the package docstring
says Ari should never set `NAIP_CAPTURE_PAYLOADS`. CLAUDE.md makes it a guardrail for changes here.

**Consequences.**
- Debugging a bad answer needs the app's own logs or a deliberate, local `NAIP_CAPTURE_PAYLOADS=true`.
- A new event field, span attribute or alert field must be checked against this rule before it is added.
