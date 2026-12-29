# naip-slack

Slack interactive requests for Nairn AI Projects apps: one verified entry point (signature, timestamp, retries,
allowed user), work before and after the ack, a typed confirmation for dangerous operations, and Approve/Reject
buttons bound to naip-agent-kit's `Approvals`. Design: [`docs/prd/146-naip-slack.md`](../../docs/prd/146-naip-slack.md).

```bash
uv add "naip-slack[starlette]>=0.1.0,<0.2"     # [starlette] for the route; FastAPI apps use it too
```

No `slack_sdk` or `slack_bolt`: HMAC, form parsing, HTTP and threads are standard library.

## A Slack route

```python
from naip.slack import SlackInteractions, WebApi, typed_confirm
from naip.slack.approvals import approval_blocks, bind_approvals
from naip.slack.starlette import interactive_endpoint

slack = SlackInteractions(signing_secret=settings.slack_signing_secret, allowed_users={settings.bryan_slack_id},
                          api=WebApi(settings.slack_bot_token))

approvals = Approvals(store, notify=lambda p: post_dm(blocks=approval_blocks(p, confirm="This runs the action.")),
                      guarded={"high_impact.action"}, ttl_s=1800)
bind_approvals(slack, approvals, run=lambda p: do_action(p.payload),
               on_decide=store.save_decider)                     # the decider is on record before decide()

slack.on_action("stop", before_ack=lambda i: store.set_stop_flag(True),   # lands before the 200
                after_ack=lambda i: finish_stop(by=i.user_id))           # runs after the reply
typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="Type RESUME to resume.",
              run=lambda i: resume(by=i.user_id))

app.add_route("/slack/interactive", interactive_endpoint(slack), methods=["POST"])
```

`SlackInteractions.handle(headers, body)` runs these checks in order, before anything else:

1. A body over `max_body_bytes` (default 1 MB) gets **413**. The Starlette route stops reading at the limit.
2. `x-slack-request-timestamp` must be an integer within `max_age_s` (default 300) of now, either way, and
   `x-slack-signature` must be `v0=` + HMAC-SHA256(secret, `v0:<timestamp>:<body>`), compared with
   `hmac.compare_digest`. Otherwise **401**, and the body is never parsed.
3. A request with `x-slack-retry-num` gets 200 and nothing runs (the first delivery already did the work).
4. The payload is parsed (`payload=` form field, JSON). A signed body that isn't one gets 400.
5. `payload["user"]["id"]` must be in `allowed_users`, and the team must equal `team_id` when it's set.
   Otherwise 200, nothing runs, and the log says "ignored: user not allowed" with no ids. `allowed_users` can be a
   callable, called per request. If it raises or returns an empty collection, every click is ignored.

A blank or whitespace signing secret raises `ValueError` at construction (and in `verify_request`).

Then the handler registered for the `action_id` (a button) or `callback_id` (a modal) runs:

- `before_ack(interaction)` on the request, before the reply. Keep it short. If it raises, the reply is 500 and
  the after-ack part doesn't run. A request path over 2.5 s logs a warning.
- `respond(interaction)` on the request: its dict is the reply body (a `view_submission`'s `response_action`).
- `after_ack(interaction)` after the reply, through `run_after` (default `start_daemon_thread`). Tests pass a
  runner that records the work or runs it inline.

`dispatch(headers, body)` is `handle()` followed by `run_after(reply.after)`. `interactive_endpoint` reads the
body on the event loop and runs `dispatch` in Starlette's thread pool, so a slow `before_ack` stalls only its
own request.

**The host must give the process CPU after the response.** Work after the ack runs once the 200 has gone. On
Cloud Run that means `--no-cpu-throttling` (CPU always allocated). The package can't check this: the app's deploy
sets it.

Every after-ack callable (`after_ack`, `run`, `on_decide`, `outcome_text`, the `chat.update` call) is wrapped
before it reaches `run_after`, so a custom runner gets the wrapped one. An exception there is logged as the action
id and the exception type, never its message or a traceback, and nothing reaches `threading.excepthook`. On the
request path, `before_ack` and `respond` are wrapped the same way and give 500.

For another Slack route (events), `verify_request(signing_secret, headers, body)` is the same check on its own.

## Approve and Reject (`naip.slack.approvals`)

`approval_blocks(pending)` is what the app's `notify` posts: a section with `pending.description` escaped (`&`,
`<`, `>`, so `<!channel>` shows as text) and cut to 3,000 characters, and Approve and Reject buttons whose `value`
is `pending.id` and nothing else. `confirm="..."` adds Slack's confirm dialog to Approve.

`bind_approvals(slack, approvals, run=..., on_decide=..., outcome_text=...)` registers both buttons. After the
ack it calls `on_decide(approval_id, user_id)`, then `approvals.decide(approval_id, "approve" | "reject",
run=run)`. The button `value` is the only field read from the click: the action runs from the `Pending` the
store returns. If `on_decide` raises, `decide()` isn't called and the record stays `pending`. Then one
`chat.update` on the clicked message says what happened: ran, failed (with the exception type), rejected,
expired, already handled, not found, or that the decision wasn't recorded. `outcome_text(result)` writes the
note instead; `result` is `decide()`'s dict, or `{"status": "not_recorded", "error": ...}`.

The package doesn't replace `Approvals`' `notify_outcome`, and the kit's `Pending` has no `decided_by`: record
the decider in your store from `on_decide`.

## Typed confirmation

`typed_confirm(slack, action_id, phrase=..., title=..., prompt=..., run=...)` makes the button `action_id`
(`confirm_button(action_id, value, text)`) open a modal asking for `phrase`. `views.open` is called on the
request (a `trigger_id` lasts 3 s) with `request_timeout_s` (default 2.0, at most 2.5). If it fails or times out,
the click still answers 200, nothing runs, and the exception type is logged. The submission is checked like any
request, then the typed text, stripped, must equal `phrase` exactly (case-sensitive). A mismatch answers
`response_action: errors` and runs nothing; a match answers `clear` and runs `run(submission)` after the ack.
`confirm_context(submission)` gives the clicked button's `value` and message. The phrase and the operation come
from the registration; the modal's `private_metadata` carries only the value and the message.

To put Approve behind it: `approval_blocks(pending, typed_confirm="APPROVE")` and
`bind_approvals(..., typed_confirm="APPROVE")`. The registered phrase is the one checked. After a correct
submission, `on_decide(approval_id, submitting_user)` runs before `decide()`, with the id from the modal's
`private_metadata`. Without the `bind_approvals` registration the typed button does nothing.

`bind_approvals(..., typed_confirm="APPROVE")` still registers the one-click Approve, so a message posted with
plain `approval_blocks(pending)` can be approved with a click. Add `typed_only=True` to make every approval typed:
the one-click Approve isn't registered, and a click on it gets the router's unknown-action reply (200) and
approves nothing. Reject stays one click. `typed_only=True` without `typed_confirm` raises `ValueError`.

## Slack calls and timeouts

`WebApi(token, timeout=10.0)` posts JSON to the Web API with urllib; its `repr` hides the token. Calls after the
ack (`chat.update`) use that timeout. The only call on the request path, `views.open`, gets `request_timeout_s`.
urllib applies a timeout to each socket operation (connect, each read), not to the whole call, so a server that
trickles bytes could take longer; Slack answers in one response, so in practice it's the call's limit.

`SlackApiError`'s `str()` is `"<method>: <code>"`: Slack's short `error` code, `http_<status>`, `timeout` or
`unknown`. It never holds a response body and is raised `from None`.

## Logs

Logger `naip.slack`. Lines carry the registered action id, an outcome and exception types. Never the payload,
message text, typed input, user, channel or team ids, or tokens, whatever `NAIP_CAPTURE_PAYLOADS` says. The
package emits no naip-obs event: decisions already emit the kit's `approval` event.

## Tests

`naip.slack.testing` has `signed_request(payload, secret="test-secret")`, `click_payload(...)`,
`typed_submission(...)` and `FakeSlackApi` (records each call and its timeout; `fail(method, error)` and
`hang(method)` script failures).

```python
from naip.slack.testing import FakeSlackApi, click_payload, signed_request

slack = SlackInteractions(signing_secret="test-secret", allowed_users={"U-test"}, api=FakeSlackApi(),
                          run_after=lambda work: work())
reply = slack.dispatch(*signed_request(click_payload("naip_approval_approve", approval_id)))
```
