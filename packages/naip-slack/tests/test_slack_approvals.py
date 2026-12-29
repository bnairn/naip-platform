from __future__ import annotations

import json

import pytest
from slack_helpers import USER, Clock, Runner, approvals_with, make, request_payment, signed

from naip.agent_kit.approvals import Pending
from naip.slack.approvals import (
    APPROVE_ACTION,
    APPROVE_TYPED_ACTION,
    REJECT_ACTION,
    SECTION_MAX,
    _cut,
    approval_blocks,
    bind_approvals,
    escape,
)
from naip.slack.confirm import callback_id
from naip.slack.testing import FakeSlackApi, click_payload, typed_submission


def _setup(*, on_decide=None, outcome_text=None, typed=None, typed_only=False, clock=None, ttl_s=600):
    api, runner, events = FakeSlackApi(), Runner(), []
    clock = clock or Clock()
    slack = make(api, run_after=runner, clock=clock)
    approvals, store = approvals_with(clock=clock, ttl_s=ttl_s)
    original_decide = approvals.decide

    def decide(approval_id, decision, run):
        events.append(("decide", approval_id, decision))
        return original_decide(approval_id, decision, run=run)

    approvals.decide = decide  # type: ignore[method-assign]

    def run(p: Pending):
        events.append(("run", p.id, dict(p.payload)))
        return "done"

    def default_on_decide(approval_id, user_id):
        events.append(("on_decide", approval_id, user_id))

    bind_approvals(slack, approvals, run=run, on_decide=on_decide or default_on_decide,
                   outcome_text=outcome_text, typed_confirm=typed, typed_only=typed_only)
    return slack, api, runner, events, approvals, store


def _click(slack, runner, action, value, **kw):
    reply = slack.dispatch(*signed(click_payload(action, value, **kw)))
    assert reply.status == 200
    runner.run_all()
    return reply


def _update_text(api: FakeSlackApi) -> str:
    (call,) = api.calls_to("chat.update")
    return call.payload["text"]


def test_approve_records_the_decider_then_decides_and_runs_the_stored_payload() -> None:
    slack, api, runner, events, approvals, store = _setup()
    approval_id = request_payment(approvals, {"to": "ana", "amount": 10})
    # The click's message and every other field claim another recipient and amount: only the id is read.
    reply = slack.dispatch(*signed(click_payload(
        APPROVE_ACTION, approval_id,
        message={"ts": "1700000000.000100", "text": "Pay mallory $9999",
                 "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "to: mallory, amount 9999"}}]},
        state={"values": {"x": {"amount": {"value": "9999"}}}}, payload={"to": "mallory"})))
    assert reply.status == 200 and events == []
    runner.run_all()
    assert events == [("on_decide", approval_id, USER), ("decide", approval_id, "approve"),
                      ("run", approval_id, {"to": "ana", "amount": 10})]
    assert store.get(approval_id).status == "executed"
    (update,) = api.calls_to("chat.update")
    assert update.payload["channel"] == "C-test" and update.payload["ts"] == "1700000000.000100"
    assert "ran" in update.payload["text"] and update.timeout is None


def test_reject_finishes_rejected_without_running() -> None:
    slack, api, runner, events, approvals, store = _setup()
    approval_id = request_payment(approvals)
    _click(slack, runner, REJECT_ACTION, approval_id)
    assert [e[0] for e in events] == ["on_decide", "decide"] and events[1][2] == "reject"
    assert store.get(approval_id).status == "rejected"
    assert "Rejected" in _update_text(api)


def test_an_expired_request_shows_expired_and_runs_nothing() -> None:
    clock = Clock()
    slack, api, runner, events, approvals, store = _setup(clock=clock, ttl_s=60)
    approval_id = request_payment(approvals)
    clock.now += 120
    reply = slack.dispatch(*signed(click_payload(APPROVE_ACTION, approval_id), timestamp=clock.now))
    assert reply.status == 200
    runner.run_all()
    assert not [e for e in events if e[0] == "run"]
    assert store.get(approval_id).status == "expired"
    assert "expired" in _update_text(api)


def test_a_second_click_shows_already_handled_and_runs_nothing() -> None:
    slack, api, runner, events, approvals, _store = _setup()
    approval_id = request_payment(approvals)
    _click(slack, runner, APPROVE_ACTION, approval_id)
    api.calls.clear()
    _click(slack, runner, APPROVE_ACTION, approval_id)
    assert [e[0] for e in events].count("run") == 1
    assert "already handled" in _update_text(api)


@pytest.mark.parametrize("value", ["no-such-id", "", "x" * 500])
def test_an_unknown_id_shows_not_found(value: str) -> None:
    slack, api, runner, events, _approvals, _store = _setup()
    _click(slack, runner, APPROVE_ACTION, value)
    assert "not found" in _update_text(api)
    assert not [e for e in events if e[0] == "run"]


def test_on_decide_raising_means_no_decision() -> None:
    def fail(approval_id, user_id):
        raise RuntimeError("store down")

    slack, api, runner, events, approvals, store = _setup(on_decide=fail)
    approval_id = request_payment(approvals)
    _click(slack, runner, APPROVE_ACTION, approval_id)
    assert events == []
    assert store.get(approval_id).status == "pending"
    assert "wasn't recorded" in _update_text(api) and "store down" not in _update_text(api)


def test_a_failing_action_and_a_failing_store_are_reported_by_type() -> None:
    slack, api, runner, _events, approvals, _store = _setup()
    approval_id = request_payment(approvals)
    approvals.store.claim = lambda *a: (_ for _ in ()).throw(ConnectionError("db"))  # type: ignore[method-assign]
    _click(slack, runner, APPROVE_ACTION, approval_id)
    assert "ConnectionError" in _update_text(api)

    api2, runner2 = FakeSlackApi(), Runner()
    slack2 = make(api2, run_after=runner2)
    approvals2, store2 = approvals_with()
    approval_id2 = request_payment(approvals2)

    def run(p):
        raise KeyError("payload detail")

    bind_approvals(slack2, approvals2, run=run)
    _click(slack2, runner2, APPROVE_ACTION, approval_id2)
    assert store2.get(approval_id2).status == "failed"
    assert "failed (KeyError)" in _update_text(api2) and "payload detail" not in _update_text(api2)


def test_outcome_text_is_the_apps_and_is_escaped() -> None:
    slack, api, runner, _events, approvals, _store = _setup(outcome_text=lambda r: f"<!channel> {r['status']}")
    approval_id = request_payment(approvals)
    _click(slack, runner, APPROVE_ACTION, approval_id)
    assert _update_text(api) == "&lt;!channel&gt; executed"


def test_outcome_text_raising_falls_back_to_the_default() -> None:
    slack, api, runner, _events, approvals, _store = _setup(outcome_text=lambda r: 1 / 0)
    approval_id = request_payment(approvals)
    _click(slack, runner, APPROVE_ACTION, approval_id)
    assert "ran" in _update_text(api)


def test_no_update_without_a_message() -> None:
    slack, api, runner, _events, approvals, store = _setup()
    approval_id = request_payment(approvals)
    _click(slack, runner, APPROVE_ACTION, approval_id, channel_id=None, message_ts=None)
    assert store.get(approval_id).status == "executed" and api.calls == []


def test_approval_blocks_carry_the_id_only_and_escape_the_description() -> None:
    approvals, store = approvals_with()
    approval_id = request_payment(approvals, {"to": "secret-recipient", "amount": 4242},
                                  description="Pay <!channel> & <https://evil.example|click> > now")
    pending = store.get(approval_id)
    blocks = approval_blocks(pending, confirm="This sends money.")
    section, actions = blocks
    assert section["text"]["text"] == "Pay &lt;!channel&gt; &amp; &lt;https://evil.example|click&gt; &gt; now"
    approve, reject = actions["elements"]
    assert (approve["action_id"], approve["value"]) == (APPROVE_ACTION, approval_id)
    assert (reject["action_id"], reject["value"]) == (REJECT_ACTION, approval_id)
    assert approve["confirm"]["text"]["text"] == "This sends money."
    dumped = json.dumps(blocks)
    assert "secret-recipient" not in dumped and "4242" not in dumped


def test_approval_blocks_cut_the_section_to_slacks_limit() -> None:
    approvals, store = approvals_with()
    pending = store.get(request_payment(approvals, description="&" * 5000))
    text = approval_blocks(pending)[0]["text"]["text"]
    assert len(text) <= SECTION_MAX and text.endswith("…") and text[:-1].endswith("&amp;")
    assert escape("a<b>&") == "a&lt;b&gt;&amp;"


@pytest.mark.parametrize(("text", "limit", "expected"), [
    ("abcd&amp;xyz", 10, "abcd&amp;…"),       # a complete entity at the end is kept
    ("abc&lt;", 7, "abc&lt;"),                  # fits: unchanged
    ("abcde&amp;xyz", 10, "abcde…"),           # half an entity (&am) is removed
    ("abcdefgh&amp;xyz", 10, "abcdefgh…"),     # a bare & is removed
    ("a&amp;bcdefgh", 10, "a&amp;bcd…"),       # an entity further back is untouched
    ("&lt;&gt;&amp;tail", 10, "&lt;&gt;…"),     # a bare & after two entities: only the & goes
])
def test_cut_keeps_complete_entities_and_drops_half_ones(text: str, limit: int, expected: str) -> None:
    result = _cut(text, limit)
    assert result == expected and len(result) <= limit


def test_approval_blocks_keep_a_complete_entity_at_the_cut() -> None:
    approvals, store = approvals_with()
    # Escaped, the description's 2,994 x's and "&amp;" fill the 2,999 characters before the ellipsis exactly.
    pending = store.get(request_payment(approvals, description="x" * (SECTION_MAX - 6) + "&" + "y" * 100))
    text = approval_blocks(pending)[0]["text"]["text"]
    assert len(text) == SECTION_MAX and text.endswith("&amp;…")


def test_typed_approve_opens_the_modal_and_decides_only_after_the_right_phrase() -> None:
    slack, api, runner, events, approvals, store = _setup(typed="APPROVE")
    approval_id = request_payment(approvals)
    blocks = approval_blocks(store.get(approval_id), typed_confirm="APPROVE", confirm="ignored with typed")
    approve = blocks[1]["elements"][0]
    assert approve["action_id"] == APPROVE_TYPED_ACTION and "confirm" not in approve

    reply = slack.dispatch(*signed(click_payload(APPROVE_TYPED_ACTION, approval_id)))
    assert reply.status == 200 and reply.after is None
    (opened,) = api.calls_to("views.open")
    assert opened.payload["trigger_id"] == "trigger-test" and opened.timeout == 2.0
    assert opened.payload["view"]["callback_id"] == callback_id(APPROVE_TYPED_ACTION)
    meta = json.loads(opened.payload["view"]["private_metadata"])
    assert meta == {"value": approval_id, "channel": "C-test", "ts": "1700000000.000100"}
    assert events == []

    wrong = slack.dispatch(*signed(typed_submission(APPROVE_TYPED_ACTION, "approve", value=approval_id)))
    assert wrong.body["response_action"] == "errors" and wrong.after is None
    runner.run_all()
    assert events == [] and store.get(approval_id).status == "pending"

    right = slack.dispatch(*signed(typed_submission(APPROVE_TYPED_ACTION, "  APPROVE ", value=approval_id,
                                                    user_id=USER)))
    assert right.body == {"response_action": "clear"}
    runner.run_all()
    assert [e[0] for e in events] == ["on_decide", "decide", "run"]
    assert events[0] == ("on_decide", approval_id, USER) and events[1][2] == "approve"
    assert store.get(approval_id).status == "executed"
    assert "ran" in _update_text(api)


def test_typed_approve_uses_the_private_metadata_id_not_the_view_state() -> None:
    slack, _api, runner, events, approvals, store = _setup(typed="APPROVE")
    real, other = request_payment(approvals), request_payment(approvals)
    payload = typed_submission(APPROVE_TYPED_ACTION, "APPROVE", value=real,
                               extra_state={"approval": {"id": {"type": "plain_text_input", "value": other}}})
    slack.dispatch(*signed(payload))
    runner.run_all()
    assert events[0][1] == real and events[1][1] == real
    assert store.get(real).status == "executed" and store.get(other).status == "pending"


def test_typed_approve_with_on_decide_raising_does_not_decide() -> None:
    def fail(approval_id, user_id):
        raise RuntimeError("no")

    slack, api, runner, events, approvals, store = _setup(on_decide=fail, typed="APPROVE")
    approval_id = request_payment(approvals)
    slack.dispatch(*signed(typed_submission(APPROVE_TYPED_ACTION, "APPROVE", value=approval_id)))
    runner.run_all()
    assert events == [] and store.get(approval_id).status == "pending"
    assert "wasn't recorded" in _update_text(api)


def test_typed_only_ignores_a_plain_approve_click_and_still_approves_when_typed() -> None:
    slack, api, runner, events, approvals, store = _setup(typed="APPROVE", typed_only=True)
    approval_id = request_payment(approvals)
    plain = slack.dispatch(*signed(click_payload(APPROVE_ACTION, approval_id)))
    assert plain.status == 200 and plain.after is None
    runner.run_all()
    assert api.calls == [] and events == [] and store.get(approval_id).status == "pending"

    slack.dispatch(*signed(typed_submission(APPROVE_TYPED_ACTION, "APPROVE", value=approval_id)))
    runner.run_all()
    assert [e[0] for e in events] == ["on_decide", "decide", "run"]
    assert store.get(approval_id).status == "executed"


def test_typed_only_still_registers_reject() -> None:
    slack, api, runner, _events, approvals, store = _setup(typed="APPROVE", typed_only=True)
    approval_id = request_payment(approvals)
    _click(slack, runner, REJECT_ACTION, approval_id)
    assert store.get(approval_id).status == "rejected" and "Rejected" in _update_text(api)


def test_typed_only_without_typed_confirm_raises() -> None:
    approvals, _store = approvals_with()
    with pytest.raises(ValueError, match="typed_confirm"):
        bind_approvals(make(FakeSlackApi()), approvals, run=lambda p: None, typed_only=True)


def test_a_typed_button_without_the_typed_registration_does_nothing() -> None:
    slack, api, runner, events, approvals, store = _setup()
    approval_id = request_payment(approvals)
    slack.dispatch(*signed(click_payload(APPROVE_TYPED_ACTION, approval_id)))
    runner.run_all()
    assert api.calls == [] and events == [] and store.get(approval_id).status == "pending"
