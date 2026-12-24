"""One verified entry point for Slack's interactive requests (button clicks and modal submissions).

    slack = SlackInteractions(signing_secret=..., allowed_users={"U123"}, api=WebApi(token))
    slack.on_action("stop", before_ack=set_stop_flag, after_ack=finish_stop)
    reply = slack.dispatch(headers, body)     # off the event loop; the adapter turns `reply` into a response

`handle()` checks, in order: body size (413), signature and timestamp (401, the body unparsed), Slack's retry
header (200, nothing runs), then the allowed user and team (200, nothing runs). Only then does a handler run:
`before_ack` and `respond` on the request, `after_ack` through `run_after` after the reply.

Logs carry the registered action id, an outcome and an exception type. Never the payload, typed input, user,
channel or team ids, or an exception's message.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Literal

from naip.obs import get_logger
from naip.slack.api import SlackApi
from naip.slack.signature import check_secret, lower_headers, verify_request

_log = get_logger("naip.slack")

SLOW_REQUEST_S = 2.5   # Slack wants the reply within 3 s
_MAX_REQUEST_TIMEOUT_S = 2.5


@dataclass(frozen=True, repr=False)
class Interaction:
    type: Literal["block_actions", "view_submission"]
    action_id: str                 # the button's action_id, or the modal's callback_id
    value: str                     # the button's value ("" for a modal)
    user_id: str
    team_id: str
    channel_id: str | None         # None for a click in a view (Home tab, modal)
    message_ts: str | None
    trigger_id: str | None
    view_state: dict | None        # modal input values (view.state.values), for view_submission
    private_metadata: str | None
    payload: dict = field(compare=False)   # the whole parsed payload; never logged

    def __repr__(self) -> str:   # content-free, in case an app logs one
        return f"Interaction(type={self.type!r}, action_id={self.action_id!r})"


@dataclass(frozen=True)
class Reply:
    status: int                    # 200, 400, 401, 413 or 500
    body: dict | None = None       # JSON for a view_submission answer (response_action)
    after: Callable[[], None] | None = None   # the after-ack work, already guarded, for the runner


# A registered handler: given the interaction, answer the request (a JSON body or None) and return the
# after-ack work (or None). Exceptions from it give 500.
_Request = Callable[[Interaction], tuple[dict | None, Callable[[], None] | None]]


def start_daemon_thread(work: Callable[[], None]) -> threading.Thread:
    """The default `run_after`: run the work on a daemon thread and return the thread (tests join it)."""
    thread = threading.Thread(target=work, name="naip-slack-after", daemon=True)
    thread.start()
    return thread


def guarded(action_id: str, what: str, work: Callable[[], object]) -> Callable[[], None]:
    """Wrap work so an exception is logged as the action id and the exception type, and goes no further."""
    def run() -> None:
        try:
            work()
        except Exception as e:  # noqa: BLE001 - logged by type only; never str(e) or a traceback
            _log.warning("slack %s failed for %s (%s)", what, action_id, type(e).__name__)
    return run


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


class SlackInteractions:
    def __init__(self, *, signing_secret: str, allowed_users: Collection[str] | Callable[[], Collection[str]],
                 api: SlackApi, team_id: str | None = None,
                 run_after: Callable[[Callable[[], None]], object] = start_daemon_thread,
                 max_age_s: int = 300, max_body_bytes: int = 1_000_000,
                 request_timeout_s: float = 2.0,
                 clock: Callable[[], float] = time.time) -> None:
        check_secret(signing_secret)
        if isinstance(allowed_users, str):
            raise TypeError("allowed_users must be a collection of user ids (or a callable returning one), not a str")
        if not (0 < request_timeout_s <= _MAX_REQUEST_TIMEOUT_S):
            raise ValueError(f"request_timeout_s must be in (0, {_MAX_REQUEST_TIMEOUT_S}], not {request_timeout_s!r}")
        if team_id is not None and not team_id.strip():
            raise ValueError("team_id is blank; pass None to skip the team check")
        self._secret = signing_secret
        self._allowed = allowed_users
        self.api, self.team_id, self.run_after = api, team_id, run_after
        self.max_age_s, self.max_body_bytes = max_age_s, max_body_bytes
        self.request_timeout_s, self.clock = request_timeout_s, clock
        self._handlers: dict[str, _Request] = {}

    def __repr__(self) -> str:
        return f"SlackInteractions(actions={sorted(self._handlers)!r})"

    # Registration

    def on_action(self, action_id: str, *, before_ack: Callable[[Interaction], None] | None = None,
                  after_ack: Callable[[Interaction], None] | None = None,
                  respond: Callable[[Interaction], dict | None] | None = None) -> None:
        """Register a button `action_id` or a modal `callback_id`.

        `before_ack` and `respond` run on the request, before the reply; `respond`'s dict is the reply body (a
        view_submission's `response_action`). If either raises, the reply is 500 and `after_ack` doesn't run.
        `after_ack` runs after the reply through `run_after`."""
        def request(i: Interaction) -> tuple[dict | None, Callable[[], None] | None]:
            if before_ack is not None:
                before_ack(i)
            body = respond(i) if respond is not None else None
            return body, (lambda: after_ack(i)) if after_ack is not None else None
        self.register(action_id, request)

    def register(self, action_id: str, request: _Request) -> None:
        """Lower-level registration used by `typed_confirm` and `bind_approvals`: `request(interaction)` returns
        (reply body, after-ack work or None). Prefer `on_action`."""
        if not isinstance(action_id, str) or not action_id:
            raise ValueError("action_id is blank")
        if action_id in self._handlers:
            raise ValueError(f"action {action_id!r} is already registered")
        self._handlers[action_id] = request

    # Requests

    def handle(self, headers: Mapping[str, str], body: bytes) -> Reply:
        """Run the checks, then the handler's request part. Returns the Reply with `after` set but not started."""
        start = self.clock()
        if len(body) > self.max_body_bytes:
            _log.info("slack request rejected: body too large")
            return Reply(413)
        if not verify_request(self._secret, headers, body, now=start, max_age_s=self.max_age_s):
            _log.info("slack request rejected: bad signature or timestamp")
            return Reply(401)
        if "x-slack-retry-num" in lower_headers(headers):
            _log.info("slack request ignored: retry")
            return Reply(200)
        payload = self._parse(body)
        if payload is None:
            _log.info("slack request rejected: unreadable payload")
            return Reply(400)
        if not self._user_allowed(payload):
            _log.info("slack request ignored: user not allowed")
            return Reply(200)
        interaction = self._interaction(payload)
        if interaction is None:
            _log.info("slack request ignored: unsupported interaction")
            return Reply(200)
        request = self._handlers.get(interaction.action_id)
        if request is None:
            _log.info("slack request ignored: unknown action")
            return Reply(200)
        action_id = interaction.action_id
        try:
            reply_body, after = request(interaction)
        except Exception as e:  # noqa: BLE001 - logged by type only; the reply tells Slack the click failed
            _log.warning("slack request failed for %s (%s)", action_id, type(e).__name__)
            return Reply(500)
        finally:
            elapsed = self.clock() - start
            if elapsed > SLOW_REQUEST_S:
                _log.warning("slack request path for %s took %.1f s (Slack allows 3 s)", action_id, elapsed)
        return Reply(200, reply_body, guarded(action_id, "after-ack work", after) if after is not None else None)

    def dispatch(self, headers: Mapping[str, str], body: bytes) -> Reply:
        """`handle()`, then hand `reply.after` to `run_after`. What the adapters call, off the event loop."""
        try:
            reply = self.handle(headers, body)
        except Exception as e:  # noqa: BLE001 - nothing reaches the framework's error handler
            _log.warning("slack request failed (%s)", type(e).__name__)
            return Reply(500)
        if reply.after is not None:
            try:
                self.run_after(reply.after)
            except Exception as e:  # noqa: BLE001 - the reply stands; the runner's failure is logged by type
                _log.warning("slack run_after failed (%s)", type(e).__name__)
        return reply

    # Parsing and checks (only after the signature passed)

    @staticmethod
    def _parse(body: bytes) -> dict | None:
        try:
            form = urllib.parse.parse_qs(body.decode("utf-8"), keep_blank_values=True)
            values = form.get("payload") or []
            payload = json.loads(values[0]) if len(values) == 1 else None
        except (UnicodeDecodeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _user_allowed(self, payload: dict) -> bool:
        user = _dict(payload.get("user"))
        user_id = _str(user.get("id"))
        if not user_id:
            return False
        try:
            allowed = self._allowed() if callable(self._allowed) else self._allowed
            if isinstance(allowed, str) or not allowed or user_id not in allowed:
                return False
        except Exception as e:  # noqa: BLE001 - fail closed; logged by type only
            _log.warning("slack allowed_users failed (%s); ignoring the request", type(e).__name__)
            return False
        if self.team_id is not None:
            team = _str(_dict(payload.get("team")).get("id")) or _str(user.get("team_id"))
            if team != self.team_id:
                return False
        return True

    @staticmethod
    def _interaction(payload: dict) -> Interaction | None:
        kind = payload.get("type")
        user = _dict(payload.get("user"))
        team_id = _str(_dict(payload.get("team")).get("id")) or _str(user.get("team_id")) or ""
        common = {"user_id": _str(user.get("id")) or "", "team_id": team_id,
                  "trigger_id": _str(payload.get("trigger_id")), "payload": payload}
        if kind == "block_actions":
            actions = payload.get("actions")
            if not isinstance(actions, list) or not actions or not isinstance(actions[0], dict):
                return None
            action = actions[0]
            action_id = _str(action.get("action_id"))
            if not action_id:
                return None
            container = _dict(payload.get("container"))
            channel = _str(_dict(payload.get("channel")).get("id")) or _str(container.get("channel_id"))
            ts = _str(_dict(payload.get("message")).get("ts")) or _str(container.get("message_ts"))
            return Interaction(type="block_actions", action_id=action_id, value=_str(action.get("value")) or "",
                               channel_id=channel, message_ts=ts, view_state=None, private_metadata=None, **common)
        if kind == "view_submission":
            view = _dict(payload.get("view"))
            callback_id = _str(view.get("callback_id"))
            if not callback_id:
                return None
            return Interaction(type="view_submission", action_id=callback_id, value="", channel_id=None,
                               message_ts=None, view_state=_dict(_dict(view.get("state")).get("values")),
                               private_metadata=_str(view.get("private_metadata")), **common)
        return None
