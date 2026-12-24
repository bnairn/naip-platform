"""Offline test helpers: signed requests, click and submission payloads, and a fake Slack API.

    headers, body = signed_request(click_payload("naip_approval_approve", approval_id))
    reply = slack.handle(headers, body)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

from naip.slack.api import SlackApiError
from naip.slack.confirm import BLOCK_ID, INPUT_ID, callback_id


def signed_request(payload: dict, *, secret: str = "test-secret", timestamp: float | None = None,
                   retry: int | None = None) -> tuple[dict[str, str], bytes]:
    """Headers and a form body (`payload=<json>`) signed the way Slack signs them."""
    body = urllib.parse.urlencode({"payload": json.dumps(payload)}).encode("utf-8")
    ts = str(int(time.time() if timestamp is None else timestamp))
    signature = "v0=" + hmac.new(secret.encode("utf-8"), b"v0:" + ts.encode() + b":" + body,
                                 hashlib.sha256).hexdigest()
    headers = {"content-type": "application/x-www-form-urlencoded", "x-slack-request-timestamp": ts,
               "x-slack-signature": signature}
    if retry is not None:
        headers["x-slack-retry-num"] = str(retry)
        headers["x-slack-retry-reason"] = "http_timeout"
    return headers, body


def click_payload(action_id: str, value: str = "", *, user_id: str = "U-test", team_id: str = "T-test",
                  channel_id: str | None = "C-test", message_ts: str | None = "1700000000.000100",
                  trigger_id: str = "trigger-test", **extra: object) -> dict:
    """A `block_actions` payload for one button click. `extra` adds or overrides top-level fields."""
    payload: dict = {"type": "block_actions", "user": {"id": user_id, "team_id": team_id}, "team": {"id": team_id},
                     "trigger_id": trigger_id, "actions": [{"type": "button", "action_id": action_id, "value": value}]}
    if channel_id is not None:
        payload["channel"] = {"id": channel_id}
    if message_ts is not None:
        payload["message"] = {"ts": message_ts, "text": ""}
        payload["container"] = {"type": "message", "message_ts": message_ts, "channel_id": channel_id}
    payload.update(extra)
    return payload


def typed_submission(action_id: str, text: str, *, value: str = "", channel_id: str | None = "C-test",
                     message_ts: str | None = "1700000000.000100", user_id: str = "U-test",
                     team_id: str = "T-test", private_metadata: str | None = None,
                     extra_state: dict | None = None) -> dict:
    """A `view_submission` payload for the typed confirmation registered on `action_id`, with `text` typed.
    `private_metadata` overrides the one the modal would carry."""
    meta = private_metadata if private_metadata is not None else json.dumps(
        {"value": value, "channel": channel_id, "ts": message_ts})
    values: dict = {BLOCK_ID: {INPUT_ID: {"type": "plain_text_input", "value": text}}}
    values.update(extra_state or {})
    return {"type": "view_submission", "user": {"id": user_id, "team_id": team_id}, "team": {"id": team_id},
            "trigger_id": "trigger-test",
            "view": {"id": "V-test", "type": "modal", "callback_id": callback_id(action_id),
                     "private_metadata": meta, "state": {"values": values}}}


@dataclass(frozen=True)
class Call:
    method: str
    payload: dict
    timeout: float | None


@dataclass
class FakeSlackApi:
    """A SlackApi that records each call and the timeout it got.

    `fail(method, error)` makes that method raise `error` (a SlackApiError for a code given as a str).
    `hang(method)` makes it wait out its timeout (`hang_s` when it has none) and raise SlackApiError "timeout"."""

    hang_s: float = 5.0
    calls: list[Call] = field(default_factory=list)
    _errors: dict[str, Exception] = field(default_factory=dict)
    _hangs: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def fail(self, method: str, error: Exception | str) -> None:
        self._errors[method] = SlackApiError(method, error) if isinstance(error, str) else error

    def hang(self, method: str) -> None:
        self._hangs.add(method)

    def calls_to(self, method: str) -> list[Call]:
        with self._lock:
            return [c for c in self.calls if c.method == method]

    def call(self, method: str, payload: dict, *, timeout: float | None = None) -> dict:
        with self._lock:
            self.calls.append(Call(method, payload, timeout))
        if method in self._hangs:
            time.sleep(self.hang_s if timeout is None else timeout)
            raise SlackApiError(method, "timeout")
        if method in self._errors:
            raise self._errors[method]
        return {"ok": True}
