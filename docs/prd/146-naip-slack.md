Issue: bnairn/naip-platform#146

# naip-slack 0.1.0: a signed Slack interactive route, an allowed-user check and Approve/Reject bound to Approvals

Status: proposed. Bryan merging this file approves it. The planner then splits it into build issues.

## Need

Two apps take button clicks from Slack and act on them for Bryan. Detailed evidence is kept privately.

| App (by shape) | Today | What it would use |
|---|---|---|
| **A: a Slack assistant service** (Starlette on a serverless host, CPU allocated outside requests) | Has its own interactive route and an events route. Each one checks Slack's signature with a 5-minute timestamp window, skips Slack's retries and ignores anyone but Bryan. Its clicks start work on a worker thread after the ack. Its approval queue is its own, not `naip.agent_kit.Approvals`: Bryan chose that when the agent kit shipped. | The signature check, the allowed-user check and the retry skip on both routes. Its buttons and its queue stay. |
| **B: a planned app** (FastAPI on a serverless host; PRD merged, build under way) | Nothing yet. Its PRD needs Approve/Reject buttons bound to `Approvals`, a hook that records who decided before `decide()` runs, a stop action whose first write must land before the ack, and a typed confirmation to undo the stop. Bryan chose to build this package first, so the app has no local copy. | The whole package. |

The other in-scope apps don't take Slack clicks. The work-graph service reads Slack but has no interactive route.
One app approves from push-notification links, not Slack. The flight-tracking app and the digital twin have no
approvals.

**Duplicated code:** the signature check, the user check and the retry skip. A has them today and B needs them.
The check is about ten lines, but it decides whether a click from the internet can make an app act, and its
details are easy to get wrong: a blank signing secret, a timestamp from the future, a comparison that leaks time
through its runtime, a payload parsed before the check.

**What weakens the case.** The shared part is small: a few dozen lines in A. The `Approvals`-bound buttons and the
typed confirmation have one user today (B), because A keeps its own queue. They are in the package because Bryan
chose no local copy for B. They are also where the rule "the stored payload runs, never text from the click" is
enforced, and a third app with approvals would get them for free. A deletes little: a local check on two routes.
Its value is that both apps take clicks through one tested check.

## Problem

- Each app that takes Slack clicks writes its own signature check, user check and retry skip. Each one is a
  security boundary: a mistake lets someone who isn't Bryan approve an action.
- `Approvals.decide()` takes a decision the app "has already authenticated" (`approvals.py:151`). Today nothing
  shared turns a Slack click into an authenticated decision, so each app wires it up again. That includes reading
  the approval id from the button and never reading the payload from the message.
- Slack wants an answer within 3 seconds. Each app has to decide which work happens before the ack and which
  after it, and has to remember that work after the ack needs a host that doesn't throttle the CPU.
- The kit's `Pending` records who asked (`user`, `approvals.py:43`) but not who decided. An app that wants the
  decider on record has to write it itself, before `decide()` runs.

## Goals

1. **One verified entry point for Slack's interactive requests.** `SlackInteractions.handle(headers, body)` runs
   these checks in order, before any other work:
   - Signature and timestamp. The `x-slack-request-timestamp` must be an integer within `max_age_s` (default 300)
     of now in either direction. The `x-slack-signature` must equal `v0=` + HMAC-SHA256(signing secret,
     `v0:<timestamp>:<raw body>`), compared with `hmac.compare_digest`. A missing or bad value gets **401**, and
     the body isn't parsed. A body over `max_body_bytes` (default 1 MB) gets 413 before the HMAC.
   - A blank signing secret raises at construction, so the route never runs with an empty key.
   - Retries: a request with `x-slack-retry-num` gets 200, and nothing else runs.
   - The payload is parsed only after the signature check passes (`payload=` form field, JSON).
   - The allowed-user check: `payload["user"]["id"]` must be in `allowed_users`, and the team must match when
     `team_id` is set. Anything else gets 200 and nothing else: no handler or hook runs, no store write and no
     Slack call. The log line says "ignored: user not allowed" with no ids. `allowed_users` can be a callable,
     for an app that resolves Bryan's id once by email. If it raises or returns an empty set, every click is
     ignored (fail closed).
2. **Work before the ack and work after it.** A handler is registered for each `action_id` (or modal
   `callback_id`) with two optional parts:
   - `before_ack(interaction)` runs on the request, before the 200. It is for short writes that must land even if
     everything after the ack stalls (B's stop flag). If it raises, the reply is 500, so Slack shows Bryan that
     the click failed, and the after-ack part doesn't run.
   - `after_ack(interaction)` runs after `handle()` returns, through the app's `run_after` (default: a daemon
     thread, as A does today). Tests pass a runner that runs the work inline.
   - `handle()` logs a warning when the request path itself took more than 2.5 s (counting `before_ack`). It can't
     stop a slow hook. Keeping it short is the app's job.
   - **The request path doesn't block the server's event loop.** `handle()` and `dispatch()` are synchronous.
     `interactive_endpoint` reads the body on the loop and then runs `dispatch` off it
     (`await starlette.concurrency.run_in_threadpool(interactions.dispatch, headers, body)`), so a slow
     `before_ack` or Slack call stalls only that request, never the app's other requests on the instance.
   - **Slack calls on the request path have their own timeout.** `SlackApi.call` takes a `timeout`. The package's
     only request-path call is `views.open` (Goal 4), made with `request_timeout_s` (default 2.0 s; the
     constructor raises `ValueError` outside `0 < request_timeout_s <= 2.5`). Calls after the ack (`chat.update`)
     use the `WebApi`'s own timeout (default 10 s). A request-path call that times out or fails answers 200, runs
     nothing, and logs the action id and the exception type.
   - **Every after-ack callable is guarded.** The package wraps the `after` work before it reaches `run_after`
     (so custom runners get the wrapped one too): `after_ack`, `run`, `on_decide`, an app's `outcome_text` and the
     `chat.update` call. An exception there is caught and logged as the action id and the exception type only, never
     `str(exc)` or a traceback. Nothing escapes to `threading.excepthook`, which would print the whole traceback to
     stderr. App code on the request path (`before_ack`, `respond`) is guarded the same way and gives 500, so
     nothing reaches the framework's error handler either.
   - **What the host must provide:** work after the ack needs CPU after the response is sent. On Cloud Run that
     means `--no-cpu-throttling` (CPU always allocated). The package can't check the host: each app's deploy sets
     the flag, and each app's migration step names that deploy check (see "Safety claims").
3. **Approve/Reject bound to `naip.agent_kit.Approvals`** (`naip.slack.approvals`):
   - `approval_blocks(pending, ...)` builds a section with the escaped `pending.description` and Approve and Reject
     buttons whose `value` is `pending.id` and nothing else.
   - `bind_approvals(interactions, approvals, run=..., on_decide=...)` registers both buttons. After the ack it calls
     `on_decide(approval_id, user_id)`, then `approvals.decide(approval_id, "approve" | "reject", run=run)`. The
     action runs from the `Pending` the store returns. The click's message text, blocks and any other field are
     never read.
   - `on_decide` is where an app records who decided (B's store writes the decider while the record is still
     `pending`). If it raises, `decide()` isn't called, the record stays `pending` until it expires, and the
     message says the decision wasn't recorded.
   - Afterwards the package updates the message (`chat.update`) with a status note: executed, failed (with the
     exception type), rejected, expired, already handled or not found. `outcome_text` lets the app write its own.
   - It doesn't replace the app's `notify` or `notify_outcome`. `approval_blocks` is what the app's `notify` posts.
4. **A typed confirmation for dangerous operations.**
   - `typed_confirm(interactions, action_id, phrase=..., title=..., run=...)` makes a button open a modal
     (`views.open` with the click's `trigger_id`, on the request path, because a `trigger_id` lasts 3 s).
     The modal asks Bryan to type `phrase`.
   - `views.open` is made with `request_timeout_s` (Goal 2), so a slow Slack API can't hold the reply past 3 s.
   - On `view_submission`, the same signature and user checks run first. Then the stripped input is compared with
     `phrase`, case-sensitive. A mismatch answers `response_action: errors`, and the modal stays open with nothing
     run. A match answers `response_action: clear` and runs `run(interaction)` after the ack.
   - The phrase and the operation come from the registration in code. The modal's `private_metadata` carries
     only the button's `value` (an id) and the message to update, and never selects the phrase or the operation.
   - `approval_blocks(..., typed_confirm="APPROVE")` puts the Approve button behind the same modal. Reject never
     needs it. On that path the decider rule of Goal 3 holds unchanged: after a correct submission, and after the
     ack, the package calls `on_decide(approval_id, submitting_user_id)` and only then `approvals.decide(approval_id,
     "approve", run=run)`. If `on_decide` raises, `decide()` isn't called, the record stays `pending`, and the
     message says the decision wasn't recorded. The approval id comes from the modal's `private_metadata`. The
     typed text is read only for the phrase comparison, and nothing else from the submission is read.
5. **A signature check for other Slack routes.** `verify_request(signing_secret, headers, body, now=None)` is the
   same check as Goal 1, public, so an app's events route can use it without the interactive dispatch.
6. **Content-free by default.** Logs carry the action id, the outcome and counts. They never carry the payload,
   message text, typed input, user ids, channel ids or tokens. No new naip-obs event: decisions already emit the
   kit's `approval` event (`approvals.py:106`). Typed input and payloads are never logged, even with
   `NAIP_CAPTURE_PAYLOADS` on.
7. **Testable offline.** `naip.slack.testing` signs a request with a test secret (`signed_request(...)`) and
   provides `FakeSlackApi`, which records `chat.update` and `views.open` calls.

## Non-goals

- **No general messaging:** no `chat.postMessage` helpers, threads, files, the Home tab or the Block Kit builder
  beyond the approval and confirm blocks. Apps post their own messages and call `approval_blocks` from `notify`.
- **No OAuth installs or multi-workspace token storage.** Each app has one bot token from its own settings.
- **No Events API dispatch** (`url_verification`, event callbacks, event de-duplication). Apps get
  `verify_request` only.
- **No slash commands, shortcuts, link unfurls or socket mode.**
- **No store, no executor and no approval state.** The state machine stays in `naip.agent_kit.Approvals`. The
  app's store records the decider. This package passes ids between them.
- **No change to naip-agent-kit.** `Pending` doesn't gain a `decided_by` field (open question 3).
- **No migration of A's own queue or buttons.** A keeps its queue (Bryan's choice) and only swaps its checks.
- **No `slack_sdk` / `slack_bolt`.** See Dependencies.
- **No template change.** Generated apps don't have a Slack route. A copier option can follow when a third app
  needs one.

## Public API sketch

```python
# naip.slack: core, no framework and no naip-agent-kit import
@dataclass(frozen=True)
class Interaction:
    type: Literal["block_actions", "view_submission"]
    action_id: str                 # the button's action_id, or the modal's callback_id
    value: str                     # the button's value ("" for a modal)
    user_id: str
    team_id: str
    channel_id: str | None         # None for a click in a view (Home tab, modal)
    message_ts: str | None
    trigger_id: str | None
    view_state: dict | None        # modal input values, for view_submission
    private_metadata: str | None
    payload: dict                  # the whole parsed payload; never logged

@dataclass(frozen=True)
class Reply:
    status: int                    # 200, 401, 413 or 500
    body: dict | None = None       # JSON for a view_submission answer (response_action)
    after: Callable[[], None] | None = None   # the after-ack work, for the runner

class SlackApi(Protocol):
    def call(self, method: str, payload: dict, *, timeout: float | None = None) -> dict: ...
        # raises SlackApiError(method, error_code); timeout=None means the client's default

class SlackApiError(Exception): ...
    # str() is "<method>: <error_code>" and nothing else. error_code is Slack's short `error` code when it
    # matches [a-z0-9_]{1,64}, "http_<status>" for an HTTP error, "timeout", or "unknown". No response body, and
    # WebApi raises it `from None`, so no chained exception carries one either.

class WebApi(SlackApi):
    def __init__(self, token: str, *, timeout: float = 10.0): ...   # urllib, JSON; repr hides the token

def verify_request(signing_secret: str, headers: Mapping[str, str], body: bytes, *,
                   now: float | None = None, max_age_s: int = 300) -> bool: ...

class SlackInteractions:
    def __init__(self, *, signing_secret: str, allowed_users: Collection[str] | Callable[[], Collection[str]],
                 api: SlackApi, team_id: str | None = None,
                 run_after: Callable[[Callable[[], None]], None] = start_daemon_thread,
                 max_age_s: int = 300, max_body_bytes: int = 1_000_000,
                 request_timeout_s: float = 2.0,                   # Slack calls before the ack (views.open)
                 clock: Callable[[], float] = time.time): ...      # blank signing_secret raises ValueError
    def on_action(self, action_id: str, *, before_ack: Callable[[Interaction], None] | None = None,
                  after_ack: Callable[[Interaction], None] | None = None,
                  respond: Callable[[Interaction], dict | None] | None = None) -> None: ...
        # respond: a synchronous view_submission answer (the typed-confirm check uses it)
    def handle(self, headers: Mapping[str, str], body: bytes) -> Reply: ...
        # runs the checks, then before_ack; returns the Reply with `after` set (not yet started)
    def dispatch(self, headers: Mapping[str, str], body: bytes) -> Reply: ...
        # handle() and then run_after(reply.after): what the adapters call, off the event loop

def typed_confirm(interactions: SlackInteractions, action_id: str, *, phrase: str, title: str,
                  prompt: str, run: Callable[[Interaction], None]) -> None: ...
def confirm_button(action_id: str, value: str, text: str) -> dict: ...   # a button that opens the modal

# naip.slack.starlette (extra [starlette]; FastAPI apps use it too)
def interactive_endpoint(interactions: SlackInteractions) -> Callable[[Request], Awaitable[Response]]: ...
    # awaits the body, then run_in_threadpool(interactions.dispatch, ...)

# naip.slack.approvals (imports naip.agent_kit.approvals)
def approval_blocks(pending: Pending, *, approve_text: str = "Approve", reject_text: str = "Reject",
                    confirm: str | None = None,          # Slack's confirm dialog text on Approve
                    typed_confirm: str | None = None) -> list[dict]: ...   # a phrase: Approve opens the modal
def bind_approvals(interactions: SlackInteractions, approvals: Approvals, *, run: Callable[[Pending], Any],
                   on_decide: Callable[[str, str], None] | None = None,
                   outcome_text: Callable[[dict], str] | None = None) -> None: ...

# naip.slack.testing
def signed_request(payload: dict, *, secret: str = "test-secret", timestamp: float | None = None,
                   retry: int | None = None) -> tuple[dict[str, str], bytes]: ...
class FakeSlackApi(SlackApi): ...   # records calls and the timeout each got; scripted errors and hangs
```

Usage (app B's shape: FastAPI, an `Approvals` over its own store, a stop action):

```python
from naip.slack import SlackInteractions, WebApi, typed_confirm
from naip.slack.approvals import approval_blocks, bind_approvals
from naip.slack.starlette import interactive_endpoint

s = get_settings()
slack = SlackInteractions(signing_secret=s.slack_signing_secret.get_secret_value(),
                          allowed_users={s.bryan_slack_user_id},
                          api=WebApi(s.slack_bot_token.get_secret_value()))

approvals = Approvals(store, notify=lambda p: post_dm(blocks=approval_blocks(p, confirm="This runs the action.")),
                      guarded={"high_impact.action"}, ttl_s=1800)
bind_approvals(slack, approvals, run=lambda p: do_action(p.payload),
               on_decide=store.save_decider)                   # decider on record before decide()

slack.on_action("stop", before_ack=lambda i: store.set_stop_flag(True),   # lands before the 200
                after_ack=lambda i: finish_stop(by=i.user_id))            # needs --no-cpu-throttling
typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="Type RESUME to resume.",
              run=lambda i: resume(by=i.user_id))

api.add_route("/slack/interactive", interactive_endpoint(slack), methods=["POST"])
```

App A's shape keeps its own dispatch. Its routes call `verify_request(...)` and then check the user against the
same id, or build a `SlackInteractions` and register its existing button handlers with `on_action(...,
after_ack=...)` (open question 2).

## Dependencies

- **naip-agent-kit** (`>=0.4.0,<0.5`): `Approvals`, `Pending` and `MemoryStore` (for tests). Only
  `naip.slack.approvals` imports it. Importing the kit loads naip-llm, which imports the `anthropic` SDK only
  inside a backend's methods (`backends.py:55`). So the import adds no SDK load to a cold start. A test checks it.
- **naip-obs**: `get_logger` for the content-free log lines. No spans or events of its own: an app that wants a
  trace wraps its handlers in its own `RunContext`, as B's PRD does.
- **naip-config: not needed.** The package reads no environment variables. Apps pass the signing secret, the token
  and the allowed ids from their own settings (A's config module, B's pydantic settings), so no new `NAIP_*`
  names. That keeps one source of truth for each secret.
- **Starlette**, as an optional extra `[starlette]`, for `interactive_endpoint` only. Both apps already have it
  (A directly, B through FastAPI), so it adds nothing to either lock.
- **No new third-party dependency.** HMAC, form parsing, HTTP calls and threads are standard library
  (`hmac`, `hashlib`, `urllib`, `json`, `threading`), as in naip-alerts' Slack webhook channel. `slack_sdk`'s
  `SignatureVerifier` would give us the check in one call, but it brings a large SDK for about ten lines, and
  `slack_bolt` would bring its own app object and dispatch, replacing A's routes instead of sitting under them.

## Acceptance criteria

All tests offline, with `signed_request`, `FakeSlackApi`, naip-agent-kit's `MemoryStore` and an inline runner.

- [ ] `naip-slack` 0.1.0 in the workspace (`packages/naip-slack/`, `src/naip/slack/`) with README, CHANGELOG and
      tests. `scripts/verify.py` passes, and coverage stays at or above the CI gate.
- [ ] Signature: a correct request passes. A wrong signature, a missing header, a non-integer timestamp, a
      timestamp 301 s old and one 301 s in the future each get 401. For each, no handler or hook runs, no store
      record changes, `FakeSlackApi` records no call, and the body is never parsed (a body that isn't valid form
      data still gets 401, not 400 or 500). The comparison uses `hmac.compare_digest` (checked by patching it).
- [ ] A body over `max_body_bytes` gets 413. A blank or whitespace signing secret raises `ValueError` at
      construction, and so does `verify_request` with one.
- [ ] Retry: a correctly signed request with `x-slack-retry-num: 1` gets 200, and nothing runs.
- [ ] Wrong user: a correctly signed Approve from a user not in `allowed_users` gets 200. `on_decide`,
      `decide()`, `before_ack` and `after_ack` aren't called, the `MemoryStore` record is still `pending`, and
      no Slack call is made. The same holds for a wrong `team_id` when one is set, for an `allowed_users`
      callable that raises, and for one that returns an empty set.
- [ ] Order: `before_ack` runs before `handle()` returns, and `after_ack` doesn't (with a runner that records
      instead of running). If `before_ack` raises, the reply is 500 and `after` is `None`. A request path over
      2.5 s logs one warning (fake clock).
- [ ] Approve: `on_decide(approval_id, user_id)` is called, then `decide(..., "approve", run=...)`, and `run`
      receives the `Pending` from the store. A click whose message blocks and other payload fields carry a
      different amount, recipient or text still runs exactly the stored payload. The button `value` is the only
      field read.
- [ ] Reject finishes `rejected` without running. An expired record shows "expired" and runs nothing. A second
      click shows "already handled" and runs nothing. An unknown id shows "not found". Each message update is
      one `chat.update` on the clicked message.
- [ ] `on_decide` raising: `decide()` isn't called, the record stays `pending`, and the message says the decision
      wasn't recorded.
- [ ] `approval_blocks`: the buttons' `value` is `pending.id` only. `pending.description` is escaped (`&`, `<`,
      `>`), so `<!channel>` or a `<https://...|link>` in it renders as text. The section is cut to Slack's 3,000
      characters. No payload field appears in the blocks.
- [ ] Typed confirm: the button calls `views.open` with the click's `trigger_id` before the reply. A submission
      with the wrong text (`"resume"`, `"RESUM"`, empty) answers `response_action: errors` and runs nothing. The
      exact phrase, with surrounding spaces allowed, answers `clear` and runs `run` once after the ack. A
      submission whose `private_metadata` names another operation or phrase still uses the registered one. A
      submission from a user who isn't allowed runs nothing. With `typed_confirm=` on `approval_blocks`,
      Approve opens the modal and `decide()` runs only after a correct submission.
- [ ] Typed confirm on Approve, the decider: after a correct submission, `on_decide(approval_id,
      submitting_user_id)` is called before `decide(..., "approve", run=...)` (call order recorded). If `on_decide`
      raises, `decide()` isn't called, the record stays `pending`, and the message says the decision wasn't
      recorded. The approval id is the one from `private_metadata`: a submission whose `view_state` carries
      another id in another field still decides the `private_metadata` one, and a wrong phrase calls neither.
- [ ] The 3-second budget: `views.open` on the request path is called with `timeout=2.0` by default (recorded by
      `FakeSlackApi`), and `request_timeout_s` of 0 or 3 raises `ValueError`. A `FakeSlackApi` whose `views.open`
      hangs until its timeout passes gives a 200 reply within `request_timeout_s` plus 0.5 s (with
      `request_timeout_s=0.2`), runs nothing, and logs the type only. `WebApi` passes the timeout to `urlopen`
      (tested against a local socket that accepts and never answers, so the call raises `SlackApiError(...,
      "timeout")` after about 0.2 s). `chat.update` after the ack is called without the request timeout.
- [ ] The event loop isn't blocked: through `httpx.AsyncClient` with `ASGITransport`, a request whose
      `before_ack` waits on a `threading.Event` is in flight while a second request to another route on the same
      app completes. Then the event is set and the first request returns 200.
- [ ] After-ack exceptions: with the default `start_daemon_thread` runner (the test joins the thread it
      returns), an `after_ack`, an `on_decide`, an `outcome_text`, a `run` and a `chat.update` (scripted
      `SlackApiError`) each raising with a sentinel in the message leave the sentinel out of stderr (`capfd`) and
      every log record. `threading.excepthook` is never called (patched to record), and the log line has the
      action id and the exception type. A `before_ack` raising with the sentinel gives 500 with the same
      result. `str(SlackApiError("chat.update", ...))` built from a Slack error body with the sentinel in it holds
      only the method and a code.
- [ ] Logs: a full run of every path above, with a sentinel string in the payload, the description, the typed
      input and the user, channel and team ids, leaves the sentinel out of every captured log record, also with
      `NAIP_CAPTURE_PAYLOADS=1`. `repr(WebApi("xoxb-fake"))` doesn't contain the token.
- [ ] Imports: in a fresh process, `import naip.slack` loads neither `naip.agent_kit` nor `anthropic` nor
      `starlette`, and `import naip.slack.approvals` doesn't load `anthropic`.
- [ ] `interactive_endpoint`: through Starlette's `TestClient`, a signed click returns 200 with the reply body,
      and the after-ack work runs through the runner.
- [ ] README.md lists naip-slack in its package table and both install blocks. ARCHITECTURE.md gets a naip-slack
      section and a row in the dependency table, and says the package adds no event.

## Rollout

1. **naip-slack 0.1.0.** The package and its docs, in one PR with `version = "0.1.0"`. It's a first release, so
   the PR is labelled `needs-approval` and Bryan merges it (as with naip-agent-kit, #85). Merging it releases the
   package. Add it to `releases/consumers.json` for both apps in the same PR, so later releases open pin-bump
   PRs. Until an app pins the package, `release.py propagate` skips that app.
2. **App B (the planned app):** its Slack route step builds on the package: `bind_approvals` with its store's
   decider hook, the stop action with `before_ack`, and the typed confirmation for resuming. It adds the
   dependency itself. Its deploy step checks `--no-cpu-throttling`. Step 2 needs step 1 released first. It is
   held for Bryan in that app, because it is the path that decides whether an action runs. Nothing to delete.
3. **App A (the assistant service):** both Slack routes call the package's check, `verify_request` plus the
   allowed-user check (open question 2). It deletes its local signature function and the inline retry and user
   checks. Its existing route tests must pass unchanged. Its queue, buttons and worker threads stay. Its deploy
   already allocates CPU outside requests. It touches authentication, so Bryan merges it.

Each app step is one PR in that app's repo, filed there with the app-specific detail.

## Open questions for Bryan

1. **A new package, or a module in naip-agent-kit?** **Recommended: a new package, `naip-slack`** (import
   `naip.slack`). The kit's PRD left Slack out on purpose (#72, non-goals). App A would use the route check
   without `Approvals`. And the route has to import fast for Slack's 3-second limit, which a separate package
   keeps clear of the loop and naip-llm. Downside: one more package to release and pin.
2. **How far does app A migrate?** **Recommended: the check only** (`verify_request` and the user check on both
   routes). Moving its button dispatch onto `on_action` would replace a working dispatch with about the same
   number of lines and risk the 3-second path for no gain. Revisit if it gains more Slack surfaces.
3. **Should the kit's `Pending` gain `decided_by`?** **Recommended: not now.** `on_decide` lets B write the
   decider in its own store before `decide()`, which its PRD already specifies. Putting it in the kit would
   change `ApprovalStore.claim()`'s signature, a breaking change for every store. Reconsider if a second app
   needs the decider.
4. **Default `run_after`: a daemon thread or Starlette's `BackgroundTask`?** **Recommended: a daemon thread**, as
   A does today. It doesn't depend on the framework, and tests swap it for an inline runner. Both need CPU after
   the response either way, so the host requirement in Goal 2 is the same.
5. **Typed confirmation: an exact, case-sensitive phrase per action?** **Recommended: yes**, set in code per
   action (for example `RESUME`), compared after stripping spaces. A fixed `CONFIRM` everywhere trains the hand.
   A case-insensitive match makes a typo the only defence.

## Safety claims, checked against `main`

| Claim | What enforces it today on `main` | What this PRD adds |
|---|---|---|
| The stored payload runs, never text from the click | `Approvals.decide()` gets the record back from `store.claim()` and passes that `Pending` to `run` (`approvals.py:158-176`). | `bind_approvals` reads only the button `value` (the approval id) and passes it to `decide()`. The acceptance test puts a different payload in the click and checks that the stored one ran. |
| An action runs at most once, and an expired request never runs | `ApprovalStore.claim()` is atomic, and `decide()` returns `already_handled` or `expired` (`approvals.py:59-62`, `158-168`). Each app's store must keep that contract, as the kit requires today. | Nothing new. The package shows the kit's status in the message. |
| Only the allowed user can act, and nothing is recorded for anyone else | App A's own check. Nothing shared. | `SlackInteractions.handle()` checks the user before any handler, hook, store call or Slack call, and fails closed on an empty or failing `allowed_users`. The user id is trusted only because the body passed the signature check. |
| No request runs without a valid signature | App A's own check. Nothing shared. | `verify_request` before parsing. A blank secret raises at construction. Tests for each failure. |
| The decider is on record before the action runs | Nothing in the kit: `Pending.user` is the requester (`approvals.py:43`), and `claim()` takes no user. | `bind_approvals` calls `on_decide` before `decide()`, on a plain click and after a typed-confirm submission alike. If it raises, `decide()` doesn't run. The app's store does the write (B's PRD specifies it). Tests on order for both paths. |
| A stop writes its flag before Slack gets its ack | Nothing shared. | `before_ack` runs synchronously in `handle()`. A failure gives 500 and skips the after-ack work. Test on order. |
| Work after the ack isn't throttled | **Not enforced by this package**, and it can't be. It's host configuration. App A's deploy already sets `--no-cpu-throttling`. App B's PRD requires it, with a deploy-log check. | The README and Goal 2 state the requirement. Each app's migration issue names its deploy check. |
| The route stays within Slack's 3 seconds on a cold start | naip-llm imports `anthropic` lazily (`backends.py:55`). | `import naip.slack` loads no kit, SDK or framework, and `naip.slack.approvals` loads no SDK (import test). Slow request paths are logged. |
| The route answers within Slack's 3 seconds on every request | Nothing shared. | The adapter runs `dispatch` in a thread pool, so one request can't stall the event loop. The one Slack call on the request path (`views.open`) has a 2 s timeout, separate from the 10 s after the ack. Tests: a hanging `views.open` still gets a reply in time, and a blocked request doesn't stop another. A slow `before_ack` is the app's to keep short (logged over 2.5 s). |
| No content in logs | The kit logs action names and exception types only (`approvals.py:180`, `192`). | The log test with a sentinel in every content field, also with `NAIP_CAPTURE_PAYLOADS` on. Every after-ack and request-path callable is wrapped and logs only the action id and exception type, so nothing reaches `threading.excepthook` or the framework's error handler. `SlackApiError` holds only the method and a code. Tested with the default thread runner and stderr captured. |
| Typed confirmation can't be bypassed from the modal | Nothing shared. | Phrase and operation come from code, and `private_metadata` carries only an id. The signature and user checks run on `view_submission` as well. Tests cover all of it. |
