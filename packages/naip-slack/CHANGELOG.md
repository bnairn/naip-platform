# naip-slack changelog

## 0.2.0 (2026-12-29)
- `bind_approvals(..., typed_only=True)` (with `typed_confirm`): the one-click Approve action isn't registered, so a
  plain Approve button approves nothing and every approval must be typed. `typed_only=True` without
  `typed_confirm` raises `ValueError`. The default (`False`) behaves as before.
- Cutting a long description or outcome note to 3,000 characters keeps a complete `&amp;`, `&lt;` or `&gt;` at
  the end; only an incomplete entity is removed. 0.1.0 dropped a complete one too.

## 0.1.0 (2026-12-24)
- New package (#148, PRD #146): Slack interactive requests. Depends on `naip-agent-kit>=0.4.0,<0.5` and
  `naip-obs>=0.6.0`; the `[starlette]` extra adds Starlette for the route. No `slack_sdk` or `slack_bolt`.
- `verify_request(signing_secret, headers, body)`: Slack's v0 signature with `hmac.compare_digest` and an integer
  timestamp within `max_age_s` (300) either way. A blank secret raises `ValueError`.
- `SlackInteractions(signing_secret=, allowed_users=, api=, team_id=, run_after=, max_age_s=, max_body_bytes=,
  request_timeout_s=, clock=)`: `handle()` checks size (413), signature (401, body unparsed), retries (200), then
  the allowed user and team (200, nothing runs; fails closed on a raising or empty `allowed_users`), then runs the
  handler. `on_action(action_id, before_ack=, after_ack=, respond=)`; `dispatch()` hands the after-ack work to
  `run_after` (default `start_daemon_thread`). Every app callable is wrapped and logged by exception type only.
- `typed_confirm(...)` and `confirm_button(...)`: a modal that runs an operation only after the exact phrase is
  typed. `views.open` uses `request_timeout_s` (default 2.0 s, at most 2.5). `confirm_context()` reads the
  modal's button value and message.
- `naip.slack.approvals`: `approval_blocks(pending, confirm=, typed_confirm=)` and `bind_approvals(slack,
  approvals, run=, on_decide=, outcome_text=, typed_confirm=)`. Only the button `value` (the approval id) is read;
  `on_decide(approval_id, user_id)` runs before `decide()`, and its failure means no decision. One `chat.update`
  reports the outcome.
- `naip.slack.starlette.interactive_endpoint(slack)`: reads the body up to `max_body_bytes` and runs `dispatch`
  in the thread pool.
- `WebApi(token, timeout=10.0)` (urllib; `repr` hides the token) and `SlackApiError` (`"<method>: <code>"`, no
  response body).
- `naip.slack.testing`: `signed_request`, `click_payload`, `typed_submission`, `FakeSlackApi`.
- Logs through `naip.slack` with action ids, outcomes and exception types only; no naip-obs event.
