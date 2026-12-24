from __future__ import annotations

import logging
import urllib.parse

import pytest
from slack_helpers import NOW, SECRET, TEAM, USER, Clock, Runner, approvals_with, make, request_payment, signed

from naip.slack import Interaction, SlackInteractions, start_daemon_thread
from naip.slack.approvals import APPROVE_ACTION, bind_approvals
from naip.slack.testing import FakeSlackApi, click_payload, signed_request


def _wired(allowed_users=frozenset({USER}), **kw):
    api, runner, calls = FakeSlackApi(), Runner(), []
    slack = make(api, run_after=runner, allowed_users=allowed_users, **kw)
    approvals, store = approvals_with()
    approval_id = request_payment(approvals)
    bind_approvals(slack, approvals, run=lambda p: calls.append("run"),
                   on_decide=lambda *a: calls.append("on_decide"))
    slack.on_action("stop", before_ack=lambda i: calls.append("before"), after_ack=lambda i: calls.append("after"))
    return slack, api, runner, calls, store, approval_id


def _boom():
    raise RuntimeError("directory down")


@pytest.mark.parametrize("case", ["other user", "other team", "raising callable", "empty callable", "empty set",
                                  "no user", "str from callable"])
def test_a_user_who_is_not_allowed_gets_200_and_nothing_runs(case: str, logs) -> None:
    allowed: object = frozenset({USER})
    user, team, kw = USER, TEAM, {}
    if case == "other user":
        user = "U-other"
    elif case == "other team":
        team, kw = "T-other", {"team_id": TEAM}
    elif case == "raising callable":
        allowed = _boom
    elif case == "empty callable":
        allowed = lambda: set()
    elif case == "empty set":
        allowed = frozenset()
    elif case == "str from callable":
        allowed = lambda: USER
    slack, api, runner, calls, store, approval_id = _wired(allowed, **kw)
    for action, value in ((APPROVE_ACTION, approval_id), ("stop", "")):
        payload = click_payload(action, value, user_id=user, team_id=team)
        if case == "no user":
            del payload["user"]
        reply = slack.dispatch(*signed(payload))
        assert (reply.status, reply.body, reply.after) == (200, None, None)
    runner.run_all()
    assert calls == [] and api.calls == []
    assert store.get(approval_id).status == "pending"
    messages = [r.getMessage() for r in logs.records if r.name == "naip.slack"]
    assert "slack request ignored: user not allowed" in messages
    assert USER not in logs.text() and "U-other" not in logs.text() and "directory down" not in logs.text()


def test_the_team_check_passes_for_the_right_team_and_the_callable_is_read_per_request() -> None:
    ids = {USER}
    slack, _api, runner, calls, _store, _approval_id = _wired(lambda: ids, team_id=TEAM)
    assert slack.dispatch(*signed(click_payload("stop"))).status == 200
    ids.clear()
    slack.dispatch(*signed(click_payload("stop")))
    runner.run_all()
    assert calls == ["before", "after"]


def test_a_str_for_allowed_users_is_refused() -> None:
    with pytest.raises(TypeError):
        make(allowed_users=USER)


@pytest.mark.parametrize("bad", [0, -1, 2.51, 3])
def test_request_timeout_must_be_within_the_budget(bad: float) -> None:
    with pytest.raises(ValueError):
        make(request_timeout_s=bad)


def test_other_construction_errors() -> None:
    with pytest.raises(ValueError):
        make(team_id="  ")
    slack = make()
    slack.on_action("a")
    with pytest.raises(ValueError):
        slack.on_action("a")
    with pytest.raises(ValueError):
        slack.on_action("")
    assert "a" in repr(slack) and SECRET not in repr(slack)


def test_before_ack_runs_before_the_reply_and_after_ack_after_it() -> None:
    order: list[str] = []
    runner = Runner()
    slack = make(run_after=runner)
    slack.on_action("stop", before_ack=lambda i: order.append("before"), after_ack=lambda i: order.append("after"))
    reply = slack.dispatch(*signed(click_payload("stop")))
    order.append("replied")
    assert reply.status == 200 and reply.after is not None and len(runner.work) == 1
    runner.run_all()
    assert order == ["before", "replied", "after"]


def test_handle_does_not_start_the_after_work() -> None:
    runner, ran = Runner(), []
    slack = make(run_after=runner)
    slack.on_action("stop", after_ack=lambda i: ran.append(i))
    reply = slack.handle(*signed(click_payload("stop")))
    assert ran == [] and runner.work == []
    reply.after()
    assert len(ran) == 1


def test_before_ack_raising_gives_500_and_no_after(logs) -> None:
    runner, ran = Runner(), []
    slack = make(run_after=runner)

    def fail(i):
        raise ValueError("secret-ish detail")

    slack.on_action("stop", before_ack=fail, after_ack=lambda i: ran.append(1))
    reply = slack.dispatch(*signed(click_payload("stop")))
    assert (reply.status, reply.after) == (500, None)
    assert runner.work == [] and ran == []
    assert "secret-ish detail" not in logs.text()
    assert any(r.args == ("stop", "ValueError") for r in logs.records)


def test_respond_is_the_reply_body_and_its_failure_gives_500() -> None:
    slack = make()
    slack.on_action("ok", respond=lambda i: {"response_action": "clear"})
    slack.on_action("bad", respond=lambda i: 1 / 0)
    assert slack.handle(*signed(click_payload("ok"))).body == {"response_action": "clear"}
    assert slack.handle(*signed(click_payload("bad"))).status == 500


def test_a_slow_request_path_logs_one_warning(logs) -> None:
    clock = Clock()
    slack = make(clock=clock)

    def slow(i):
        clock.now += 2.6

    slack.on_action("slow", before_ack=slow)
    slack.on_action("fast", before_ack=lambda i: None)
    assert slack.handle(*signed(click_payload("fast"))).status == 200
    assert not [r for r in logs.records if "took" in r.getMessage()]
    assert slack.handle(*signed(click_payload("slow"))).status == 200
    slow_logs = [r for r in logs.records if "took" in r.getMessage()]
    assert len(slow_logs) == 1 and slow_logs[0].levelno == logging.WARNING


def test_unknown_unsupported_and_unreadable_requests_run_nothing() -> None:
    api, runner = FakeSlackApi(), Runner()
    slack = make(api, run_after=runner)
    slack.on_action("a", before_ack=lambda i: pytest.fail("ran"))
    for payload in (click_payload("unregistered"), {**click_payload("a"), "type": "shortcut"},
                    {**click_payload("a"), "actions": []}, {**click_payload("a"), "actions": [{"value": "x"}]},
                    {"type": "view_submission", "user": {"id": USER}, "view": {}}):
        assert slack.dispatch(*signed(payload)).status == 200
    for raw in (b"payload=not-json", b"other=1", urllib.parse.urlencode({"payload": "[1]"}).encode(), b"\xff\xfe"):
        headers, body = _sign_raw(raw)
        assert slack.dispatch(headers, body).status == 400
    assert runner.work == [] and api.calls == []


def _sign_raw(body: bytes) -> tuple[dict[str, str], bytes]:
    import hashlib
    import hmac
    ts = str(int(NOW))
    sig = "v0=" + hmac.new(SECRET.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    return {"x-slack-request-timestamp": ts, "x-slack-signature": sig}, body


def test_interaction_fields_from_a_click_and_a_submission() -> None:
    seen: list[Interaction] = []
    slack = make()
    slack.on_action("a", before_ack=seen.append)
    slack.on_action("modal", before_ack=seen.append)
    slack.handle(*signed(click_payload("a", "v1")))
    payload = {"type": "view_submission", "user": {"id": USER, "team_id": TEAM}, "trigger_id": "t",
               "view": {"callback_id": "modal", "private_metadata": "m", "state": {"values": {"b": {}}}}}
    slack.handle(*signed(payload))
    click, sub = seen
    assert (click.type, click.action_id, click.value, click.user_id, click.team_id) == (
        "block_actions", "a", "v1", USER, TEAM)
    assert (click.channel_id, click.message_ts, click.trigger_id) == ("C-test", "1700000000.000100", "trigger-test")
    assert (sub.type, sub.action_id, sub.value, sub.channel_id, sub.private_metadata, sub.view_state) == (
        "view_submission", "modal", "", None, "m", {"b": {}})
    assert sub.team_id == TEAM
    assert repr(click) == "Interaction(type='block_actions', action_id='a')"


def test_dispatch_survives_a_failing_runner_and_a_failing_handle(logs) -> None:
    def broken_runner(work):
        raise RuntimeError("no threads")

    slack = make(run_after=broken_runner)
    slack.on_action("a", after_ack=lambda i: None)
    assert slack.dispatch(*signed(click_payload("a"))).status == 200

    def broken_clock() -> float:
        raise OSError("clock")

    broken = SlackInteractions(signing_secret=SECRET, allowed_users={USER}, api=FakeSlackApi(), clock=broken_clock)
    assert broken.dispatch(*signed(click_payload("a"))).status == 500
    assert "no threads" not in logs.text() and "clock" not in logs.text()


def test_start_daemon_thread_runs_the_work_on_a_daemon_thread() -> None:
    ran: list[bool] = []
    thread = start_daemon_thread(lambda: ran.append(True))
    thread.join(5)
    assert ran == [True] and thread.daemon


def test_signed_request_marks_retries() -> None:
    headers, _ = signed_request({}, retry=2)
    assert headers["x-slack-retry-num"] == "2"
