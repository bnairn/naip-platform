from __future__ import annotations

import json
import time

import pytest
from slack_helpers import Runner, make, signed

from naip.slack import confirm_button, confirm_context, typed_confirm
from naip.slack.confirm import callback_id
from naip.slack.testing import FakeSlackApi, click_payload, typed_submission


def _resume(api=None, runner=None, **kw):
    api, runner, ran = api or FakeSlackApi(), runner or Runner(), []
    slack = make(api, run_after=runner, **kw)
    typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="Type RESUME to resume.",
                  run=ran.append)
    return slack, api, runner, ran


def test_the_button_opens_the_modal_on_the_request_with_the_trigger_id() -> None:
    slack, api, _runner, ran = _resume()
    reply = slack.handle(*signed(click_payload("resume", "op-1", trigger_id="trig-9")))
    (opened,) = api.calls
    assert opened.method == "views.open" and opened.payload["trigger_id"] == "trig-9" and opened.timeout == 2.0
    view = opened.payload["view"]
    assert view["callback_id"] == callback_id("resume") and view["title"]["text"] == "Resume"
    assert json.loads(view["private_metadata"]) == {"value": "op-1", "channel": "C-test", "ts": "1700000000.000100"}
    assert reply.status == 200 and reply.after is None and ran == []


@pytest.mark.parametrize("typed", ["resume", "RESUM", "", "RESUME!", "RE SUME"])
def test_a_wrong_phrase_keeps_the_modal_open_and_runs_nothing(typed: str) -> None:
    slack, _api, runner, ran = _resume()
    reply = slack.dispatch(*signed(typed_submission("resume", typed)))
    assert reply.status == 200 and reply.body["response_action"] == "errors" and reply.after is None
    assert reply.body["errors"] == {"naip_confirm": "Type RESUME exactly to confirm."}   # never echoes the input
    runner.run_all()
    assert ran == []


@pytest.mark.parametrize("typed", ["RESUME", "  RESUME", "RESUME \n"])
def test_the_exact_phrase_clears_and_runs_once_after_the_ack(typed: str) -> None:
    slack, _api, runner, ran = _resume()
    reply = slack.dispatch(*signed(typed_submission("resume", typed)))
    assert reply.body == {"response_action": "clear"} and ran == []
    runner.run_all()
    assert len(ran) == 1 and ran[0].action_id == callback_id("resume")


def test_private_metadata_cannot_pick_another_phrase_or_operation() -> None:
    slack, _api, runner, ran = _resume()
    other: list = []
    typed_confirm(slack, "delete", phrase="DELETE", title="Delete", prompt="Type DELETE.", run=other.append)
    meta = json.dumps({"value": "x", "phrase": "ok", "operation": "delete", "callback_id": callback_id("delete")})
    wrong = slack.dispatch(*signed(typed_submission("resume", "ok", private_metadata=meta)))
    assert wrong.body["response_action"] == "errors"
    right = slack.dispatch(*signed(typed_submission("resume", "RESUME", private_metadata=meta)))
    runner.run_all()
    assert right.body == {"response_action": "clear"} and len(ran) == 1 and other == []
    assert confirm_context(ran[0]) == {"value": "x", "channel_id": None, "message_ts": None}


def test_a_submission_from_a_user_who_is_not_allowed_runs_nothing() -> None:
    slack, api, runner, ran = _resume()
    reply = slack.dispatch(*signed(typed_submission("resume", "RESUME", user_id="U-other")))
    runner.run_all()
    assert (reply.status, reply.body) == (200, None) and ran == []
    click = slack.dispatch(*signed(click_payload("resume", user_id="U-other")))
    assert click.status == 200 and api.calls == []


def test_a_hanging_views_open_answers_in_time_and_runs_nothing(logs) -> None:
    api = FakeSlackApi()
    api.hang("views.open")
    slack, api, runner, ran = _resume(api, request_timeout_s=0.2)
    started = time.monotonic()
    reply = slack.dispatch(*signed(click_payload("resume")))
    elapsed = time.monotonic() - started
    assert reply.status == 200 and reply.after is None
    assert elapsed < 0.2 + 0.5   # generous: the fake waits out exactly its 0.2 s timeout
    assert api.calls[0].timeout == 0.2 and ran == [] and runner.work == []
    assert any(r.args == ("resume", "SlackApiError") for r in logs.records)


def test_a_click_without_a_trigger_id_opens_nothing() -> None:
    slack, api, _runner, _ran = _resume()
    payload = click_payload("resume")
    del payload["trigger_id"]
    assert slack.dispatch(*signed(payload)).status == 200 and api.calls == []


def test_confirm_context_tolerates_bad_metadata() -> None:
    slack, _api, runner, ran = _resume()
    for meta in ("not json", "[1]", json.dumps({"value": 3})):
        slack.dispatch(*signed(typed_submission("resume", "RESUME", private_metadata=meta)))
    runner.run_all()
    assert [confirm_context(i) for i in ran] == [{"value": "", "channel_id": None, "message_ts": None}] * 3


@pytest.mark.parametrize("kw", [{"phrase": ""}, {"phrase": " RESUME"}, {"title": ""}, {"title": "x" * 25}])
def test_registration_errors(kw: dict) -> None:
    args = {"phrase": "RESUME", "title": "Resume", "prompt": "p", "run": print, **kw}
    with pytest.raises(ValueError):
        typed_confirm(make(), "resume", **args)


def test_confirm_button() -> None:
    assert confirm_button("resume", "v", "Resume") == {
        "type": "button", "action_id": "resume", "value": "v",
        "text": {"type": "plain_text", "text": "Resume", "emoji": False}}
