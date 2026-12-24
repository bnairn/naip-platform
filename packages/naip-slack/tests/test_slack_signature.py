from __future__ import annotations

import hmac

import pytest
from slack_helpers import NOW, SECRET, USER, Clock, Runner, approvals_with, make, request_payment, signed

from naip.slack import SlackInteractions, verify_request
from naip.slack.approvals import APPROVE_ACTION, bind_approvals
from naip.slack.testing import FakeSlackApi, click_payload, signed_request


def test_a_correct_request_passes() -> None:
    headers, body = signed(click_payload("a"))
    assert verify_request(SECRET, headers, body, now=NOW)
    assert verify_request(SECRET, {k.upper(): v for k, v in headers.items()}, body, now=NOW)


@pytest.mark.parametrize("secret", ["", "   ", "\t\n"])
def test_a_blank_secret_raises_in_verify_and_at_construction(secret: str) -> None:
    headers, body = signed(click_payload("a"))
    with pytest.raises(ValueError):
        verify_request(secret, headers, body, now=NOW)
    with pytest.raises(ValueError):
        SlackInteractions(signing_secret=secret, allowed_users={USER}, api=FakeSlackApi())


def test_verify_uses_compare_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[bytes, bytes]] = []

    def record(a, b):
        seen.append((a, b))
        return False

    monkeypatch.setattr(hmac, "compare_digest", record)
    headers, body = signed(click_payload("a"))
    assert not verify_request(SECRET, headers, body, now=NOW)
    assert len(seen) == 1 and seen[0][1] == headers["x-slack-signature"].encode()


def _bad_requests() -> dict[str, tuple[dict[str, str], bytes]]:
    good_headers, good_body = signed(click_payload(APPROVE_ACTION, "ID"))
    cases: dict[str, tuple[dict[str, str], bytes]] = {}
    cases["wrong signature"] = ({**good_headers, "x-slack-signature": "v0=" + "0" * 64}, good_body)
    cases["other secret"] = signed(click_payload(APPROVE_ACTION, "ID"), secret="other-secret")
    cases["no signature"] = ({k: v for k, v in good_headers.items() if k != "x-slack-signature"}, good_body)
    cases["no timestamp"] = ({k: v for k, v in good_headers.items() if k != "x-slack-request-timestamp"}, good_body)
    cases["non-integer timestamp"] = ({**good_headers, "x-slack-request-timestamp": "1700000000.5"}, good_body)
    cases["301 s old"] = signed(click_payload(APPROVE_ACTION, "ID"), timestamp=NOW - 301)
    cases["301 s ahead"] = signed(click_payload(APPROVE_ACTION, "ID"), timestamp=NOW + 301)
    cases["body changed"] = (good_headers, good_body + b"x")
    # Signed for a different body: the check must fail before anything tries to parse this one.
    cases["not form data"] = ({**good_headers}, b"\xff\xfe{not a form")
    return cases


@pytest.mark.parametrize("case", sorted(_bad_requests()))
def test_bad_signatures_get_401_and_nothing_runs(case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    headers, body = _bad_requests()[case]
    api, runner, calls = FakeSlackApi(), Runner(), []
    slack = make(api, run_after=runner)
    approvals, store = approvals_with()
    approval_id = request_payment(approvals)
    bind_approvals(slack, approvals, run=lambda p: calls.append("run"), on_decide=lambda *a: calls.append("decide"))
    slack.on_action("a", before_ack=lambda i: calls.append("before"), after_ack=lambda i: calls.append("after"))

    def no_parse(*a, **k):
        raise AssertionError("parsed before the signature check")

    monkeypatch.setattr(SlackInteractions, "_parse", staticmethod(no_parse))
    reply = slack.dispatch(headers, body)
    assert reply.status == 401 and reply.after is None
    assert calls == [] and runner.work == [] and api.calls == []
    assert store.get(approval_id).status == "pending"


def test_timestamps_at_the_window_edge_pass() -> None:
    for offset in (-300, 300):
        headers, body = signed(click_payload("a"), timestamp=NOW + offset)
        assert verify_request(SECRET, headers, body, now=NOW)
    headers, body = signed(click_payload("a"), timestamp=NOW - 100)
    assert not verify_request(SECRET, headers, body, now=NOW, max_age_s=60)


def test_a_body_over_the_limit_gets_413_before_the_hmac(monkeypatch: pytest.MonkeyPatch) -> None:
    slack = make(max_body_bytes=100)
    headers, body = signed(click_payload("a", "x" * 200))

    def no_hmac(*a, **k):
        raise AssertionError("HMAC computed for an oversized body")

    monkeypatch.setattr(hmac, "new", no_hmac)
    assert slack.handle(headers, body).status == 413


def test_a_retry_gets_200_and_nothing_runs() -> None:
    api, runner, calls = FakeSlackApi(), Runner(), []
    slack = make(api, run_after=runner)
    slack.on_action("a", before_ack=lambda i: calls.append("before"), after_ack=lambda i: calls.append("after"))
    headers, body = signed(click_payload("a"), retry=1)
    reply = slack.dispatch(headers, body)
    assert (reply.status, reply.body, reply.after) == (200, None, None)
    assert calls == [] and runner.work == [] and api.calls == []


def test_the_default_clock_is_wall_time() -> None:
    slack = SlackInteractions(signing_secret=SECRET, allowed_users={USER}, api=FakeSlackApi(), run_after=lambda w: w())
    calls: list[str] = []
    slack.on_action("a", before_ack=lambda i: calls.append("before"))
    assert slack.handle(*signed_request(click_payload("a", user_id=USER))).status == 200
    assert calls == ["before"]
    assert verify_request(SECRET, *signed_request(click_payload("a")))
    assert make(clock=Clock(NOW + 1000)).handle(*signed(click_payload("a"))).status != 200
