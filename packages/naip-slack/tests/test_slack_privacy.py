from __future__ import annotations

import json
import subprocess
import sys
import threading

import pytest
from slack_helpers import approvals_with, make, request_payment, signed

from naip.slack import SlackApiError, start_daemon_thread, typed_confirm
from naip.slack.approvals import APPROVE_ACTION, APPROVE_TYPED_ACTION, REJECT_ACTION, approval_blocks, bind_approvals
from naip.slack.testing import FakeSlackApi, click_payload, typed_submission

SENTINEL = "SENTINEL-c0ffee"


class Threads:
    """The default runner, keeping the threads it starts so the test can join them."""

    def __init__(self) -> None:
        self.threads: list[threading.Thread] = []

    def __call__(self, work) -> None:
        self.threads.append(start_daemon_thread(work))

    def join(self) -> None:
        for t in self.threads:
            t.join(5)
            assert not t.is_alive()


@pytest.fixture
def excepthook(monkeypatch: pytest.MonkeyPatch) -> list:
    called: list = []
    monkeypatch.setattr(threading, "excepthook", called.append)
    return called


def _raise(*_a, **_k):
    raise RuntimeError(SENTINEL)


@pytest.mark.parametrize("where", ["after_ack", "on_decide", "outcome_text", "run", "chat.update",
                                   "chat.update other", "typed run"])
def test_after_ack_exceptions_go_no_further_than_a_typed_log_line(where: str, logs, capfd, excepthook) -> None:
    api, threads = FakeSlackApi(), Threads()
    slack = make(api, run_after=threads)
    approvals, _store = approvals_with()
    approval_id = request_payment(approvals)
    slack.on_action("stop", after_ack=_raise if where == "after_ack" else None)
    typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="p",
                  run=_raise if where == "typed run" else (lambda i: None))
    if where == "chat.update":
        api.fail("chat.update", SlackApiError("chat.update", json.dumps({"ok": False, "error": SENTINEL})))
    elif where == "chat.update other":
        api.fail("chat.update", RuntimeError(SENTINEL))
    bind_approvals(slack, approvals, run=_raise if where == "run" else (lambda p: None),
                   on_decide=_raise if where == "on_decide" else None,
                   outcome_text=_raise if where == "outcome_text" else None)
    if where == "after_ack":
        payload, action = click_payload("stop"), "stop"
    elif where == "typed run":
        payload, action = typed_submission("resume", "RESUME"), "resume"
    else:
        payload, action = click_payload(APPROVE_ACTION, approval_id), APPROVE_ACTION
    reply = slack.dispatch(*signed(payload))
    threads.join()
    assert reply.status == 200 and len(threads.threads) == 1
    out, err = capfd.readouterr()
    assert SENTINEL not in out and SENTINEL not in err
    assert excepthook == []
    assert SENTINEL not in logs.text()
    typed = [r for r in logs.records if r.levelname == "WARNING"]
    assert typed, "the failure was not logged"
    if where != "run":   # a failing approved action is logged by naip-agent-kit, by action name and type
        assert any(r.args and r.args[-2:] in ((action, "RuntimeError"), (action, "SlackApiError"))
                   for r in typed), [r.getMessage() for r in typed]


def test_before_ack_raising_gives_500_with_nothing_leaked(logs, capfd, excepthook) -> None:
    threads = Threads()
    slack = make(run_after=threads)
    slack.on_action("stop", before_ack=_raise, after_ack=lambda i: None)
    reply = slack.dispatch(*signed(click_payload("stop")))
    assert reply.status == 500 and threads.threads == []
    out, err = capfd.readouterr()
    assert SENTINEL not in out + err and SENTINEL not in logs.text() and excepthook == []
    assert any(r.args == ("stop", "RuntimeError") for r in logs.records)


def test_no_content_in_any_log_on_any_path(logs, capfd, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NAIP_CAPTURE_PAYLOADS", "1")
    user, team, channel = f"U{SENTINEL}", f"T{SENTINEL}", f"C{SENTINEL}"
    api, threads = FakeSlackApi(), Threads()
    slack = make(api, run_after=threads, allowed_users={user}, team_id=team)
    approvals, store = approvals_with()
    ids = [request_payment(approvals, {"to": SENTINEL, "amount": 1}, description=f"Pay {SENTINEL}")
           for _ in range(4)]
    bind_approvals(slack, approvals, run=lambda p: SENTINEL, on_decide=lambda a, u: None, typed_confirm="APPROVE")
    slack.on_action("stop", before_ack=lambda i: None, after_ack=lambda i: None)
    typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="p", run=lambda i: None)
    ctx = {"user_id": user, "team_id": team, "channel_id": channel}
    requests = [
        click_payload(APPROVE_ACTION, ids[0], **ctx, message={"ts": "1.0", "text": SENTINEL}),
        click_payload(REJECT_ACTION, ids[1], **ctx),
        click_payload(APPROVE_ACTION, ids[0], **ctx),                     # already handled
        click_payload(APPROVE_ACTION, SENTINEL, **ctx),                   # not found
        click_payload(APPROVE_TYPED_ACTION, ids[2], **ctx),
        typed_submission(APPROVE_TYPED_ACTION, SENTINEL, value=ids[2], **ctx),   # wrong phrase
        typed_submission(APPROVE_TYPED_ACTION, "APPROVE", value=ids[2], **ctx),
        click_payload("stop", SENTINEL, **ctx),
        click_payload("resume", SENTINEL, **ctx),
        typed_submission("resume", f"RESUME {SENTINEL}", **ctx),
        typed_submission("resume", "RESUME", **ctx),
        click_payload(f"unknown-{SENTINEL}", SENTINEL, **ctx),
        click_payload("stop", SENTINEL, user_id=f"U-other-{SENTINEL}", team_id=team, channel_id=channel),
        click_payload("stop", SENTINEL, user_id=user, team_id=f"T-other-{SENTINEL}", channel_id=channel),
    ]
    for payload in requests:
        assert slack.dispatch(*signed(payload)).status == 200
    assert slack.dispatch(*signed(click_payload("stop", SENTINEL, **ctx), retry=1)).status == 200
    headers, body = signed(click_payload("stop", SENTINEL, **ctx))
    assert slack.dispatch(headers, body + SENTINEL.encode()).status == 401
    threads.join()
    assert store.get(ids[0]).status == "executed" and store.get(ids[2]).status == "executed"
    assert logs.records, "expected log lines"
    assert SENTINEL not in logs.text()
    out, err = capfd.readouterr()
    assert SENTINEL not in out + err
    assert approval_blocks(store.get(ids[3]))   # builds without error


def test_imports_stay_light() -> None:
    code = ("import sys, json\n"
            "import naip.slack\n"
            "a = [m for m in ('naip.agent_kit', 'anthropic', 'starlette') if m in sys.modules]\n"
            "import naip.slack.approvals\n"
            "b = [m for m in ('anthropic',) if m in sys.modules]\n"
            "print(json.dumps([a, b]))\n")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    assert json.loads(out.stdout) == [[], []]
