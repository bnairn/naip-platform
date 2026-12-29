from __future__ import annotations

import json
import logging
import threading
import time

import pytest
from agent_kit_helpers import SENTINEL, SHAPES, event_records, install_events, install_spans, tool_results

from naip.agent_kit import Agent, Approvals, Claim, MemoryStore, ToolRegistry
from naip.agent_kit.testing import Call, FakeLLM, Reply

USER = [{"role": "user", "content": "send it"}]


class Clock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def gate(**kw) -> tuple[Approvals, MemoryStore, list]:
    store, notified = MemoryStore(), []
    kw.setdefault("clock", Clock())
    return Approvals(store, notified.append, **kw), store, notified


def guarded_tools(ran: list) -> ToolRegistry:
    tools = ToolRegistry()

    @tools.tool(action="slack.dm", describe=lambda a: f"DM {a['name']}")
    def send_dm(name: str, text: str) -> str:
        """Send a DM."""
        ran.append((name, text))
        return "sent"

    @tools.tool(action="email.send")
    def send_email(to: str, *, ctx) -> str:
        """Send an email."""
        ran.append((to, ctx))
        return "emailed"

    @tools.tool(action="gmail.draft")
    def draft(to: str) -> str:
        """Draft an email (not guarded by the gate below)."""
        ran.append(("draft", to))
        return "drafted"

    return tools


# ------------------------------------------------------------------------------------------ in the loop

@pytest.mark.parametrize("shape", SHAPES)
def test_guarded_call_is_queued_not_run(shape):
    ran: list = []
    approvals, store, notified = gate(guarded={"slack.dm"})
    llm = FakeLLM([Reply(calls=[Call("send_dm", {"name": "Ana", "text": "hi"}),
                                Call("draft", {"to": "bo"})]), Reply("Queued.")], backend=shape)
    result = Agent(llm, guarded_tools(ran), approvals=approvals).run(USER, user="bryan")
    assert ran == [("draft", "bo")]                     # the unguarded action ran; the guarded one didn't
    [p] = store.all()
    assert (p.action, p.tool, p.payload, p.description, p.user, p.status) == (
        "slack.dm", "send_dm", {"name": "Ana", "text": "hi"}, "DM Ana", "bryan", "pending")
    assert notified == [store.get(p.id)]
    content = json.loads(tool_results(shape, result.messages)[0][1])
    assert content["status"] == "pending_approval" and content["approval_id"] == p.id
    assert result.calls[0].approval_id == p.id and result.calls[0].ok


@pytest.mark.parametrize("shape", SHAPES)
def test_guarded_call_with_no_gate_refuses(shape):
    ran: list = []
    llm = FakeLLM([Reply(calls=[Call("send_dm", {"name": "Ana", "text": "hi"})]), Reply("Could not.")],
                  backend=shape)
    result = Agent(llm, guarded_tools(ran)).run(USER)
    assert ran == []
    [(_, content, is_error)] = tool_results(shape, result.messages)
    assert "no approval gate is configured" in content and is_error is (True if shape == "anthropic" else None)
    assert result.calls[0].ok is False


@pytest.mark.parametrize("shape", SHAPES)
def test_check_refusal_reaches_the_model_and_a_failing_request_is_a_tool_failure(shape):
    ran: list = []
    approvals, store, notified = gate(guarded={"slack.dm"}, check=lambda action, payload: "outside hours")
    llm = FakeLLM([Reply(calls=[Call("send_dm", {"name": "Ana", "text": "hi"})]), Reply("ok")], backend=shape)
    result = Agent(llm, guarded_tools(ran), approvals=approvals).run(USER)
    assert json.loads(tool_results(shape, result.messages)[0][1]) == {"status": "refused", "reason": "outside hours"}
    assert store.all() == [] and notified == [] and ran == []

    def broken(p):
        raise ConnectionError("push down " + SENTINEL)

    approvals = Approvals(MemoryStore(), broken, guarded={"slack.dm"})
    llm = FakeLLM([Reply(calls=[Call("send_dm", {"name": "Ana", "text": "hi"})]), Reply("ok")], backend=shape)
    result = Agent(llm, guarded_tools(ran), approvals=approvals).run(USER)
    assert tool_results(shape, result.messages)[0][1] == "The tool failed (ConnectionError)."


def test_always_guarded_needs_approval_whatever_guarded_says():
    approvals, _, _ = gate(guarded=(), always_guarded={"improvements.file"})
    assert approvals.needs_approval("improvements.file")
    assert not approvals.needs_approval("slack.dm")
    approvals, _, _ = gate(guarded={"slack.dm"}, always_guarded={"improvements.file"})
    assert approvals.needs_approval("improvements.file") and approvals.needs_approval("slack.dm")


# ------------------------------------------------------------------------------------------ request / decide

def test_request_stores_one_pending_with_expiry_and_notifies_once():
    approvals, store, notified = gate(ttl_s=600, clock=Clock(5000.0))
    res = approvals.request("slack.dm", {"name": "Ana"}, tool="send_dm", description="DM Ana", user="bryan")
    assert res["status"] == "pending_approval"
    [p] = store.all()
    assert (p.id, p.created_at, p.expires_at, p.status) == (res["approval_id"], 5000.0, 5600.0, "pending")
    assert len(notified) == 1 and notified[0].id == p.id


def test_check_reason_refuses_and_stores_nothing():
    seen = []
    approvals, store, notified = gate(check=lambda a, p: seen.append((a, p)) or "blocked word")
    assert approvals.request("email.send", {"body": "x"}, tool="t", description="d") == {
        "status": "refused", "reason": "blocked word"}
    assert seen == [("email.send", {"body": "x"})] and store.all() == [] and notified == []


def queued(approvals: Approvals) -> str:
    return approvals.request("slack.dm", {"name": "Ana", "text": "hi"}, tool="send_dm", description="DM Ana")[
        "approval_id"]


def test_approve_runs_once_and_finishes_executed():
    outcomes = []
    approvals, store, _ = gate(notify_outcome=lambda p, s, d: outcomes.append((p.id, s, d)))
    aid = queued(approvals)
    runs = []
    res = approvals.decide(aid, "approve", run=lambda p: runs.append(p.payload) or "sent")
    assert res == {"status": "executed", "approval_id": aid, "result": "sent"}
    assert runs == [{"name": "Ana", "text": "hi"}] and store.get(aid).status == "executed"
    assert outcomes == [(aid, "executed", "")]
    assert approvals.decide(aid, "approve", run=lambda p: runs.append(1))["status"] == "already_handled"
    assert approvals.decide(aid, "reject", run=lambda p: runs.append(1))["status"] == "already_handled"
    assert len(runs) == 1


def test_a_failing_run_finishes_failed_with_the_type_only(caplog):
    caplog.set_level(logging.DEBUG)
    approvals, store, _ = gate()
    aid = queued(approvals)

    def run(p):
        raise RuntimeError("smtp said " + SENTINEL)

    assert approvals.decide(aid, "approve", run=run) == {"status": "failed", "approval_id": aid,
                                                         "error": "RuntimeError"}
    assert store.get(aid).status == "failed" and store.details[aid] == "RuntimeError"
    assert SENTINEL not in caplog.text


def test_reject_finishes_rejected_without_running():
    approvals, store, _ = gate()
    aid = queued(approvals)
    runs = []
    assert approvals.decide(aid, "reject", run=runs.append)["status"] == "rejected"
    assert runs == [] and store.get(aid).status == "rejected"


def test_expired_request_is_marked_expired_and_never_runs():
    clock = Clock()
    outcomes = []
    approvals, store, _ = gate(ttl_s=60, clock=clock, notify_outcome=lambda p, s, d: outcomes.append(s))
    aid = queued(approvals)
    clock.t += 61
    runs = []
    assert approvals.decide(aid, "approve", run=runs.append)["status"] == "expired"
    assert runs == [] and store.get(aid).status == "expired" and outcomes == ["expired"]
    assert approvals.decide(aid, "approve", run=runs.append)["status"] == "already_handled"
    assert runs == []


def test_unknown_id_and_bad_decision():
    approvals, _, _ = gate()
    assert approvals.decide("nope", "approve", run=lambda p: None) == {"status": "not_found", "approval_id": "nope"}
    with pytest.raises(ValueError):
        approvals.decide(queued(approvals), "maybe", run=lambda p: None)  # type: ignore[arg-type]


def race_once() -> tuple[str, list, list]:
    approvals, _, _ = gate()
    aid = queued(approvals)
    runs: list = []
    results: list = []
    barrier = threading.Barrier(2)

    def run(p):
        runs.append(p.id)
        time.sleep(0.005)
        return "ok"

    def worker():
        barrier.wait()
        results.append(approvals.decide(aid, "approve", run=run)["status"])

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return aid, runs, results


def test_two_threads_deciding_at_once_run_the_action_once():
    for _ in range(20):
        aid, runs, results = race_once()
        assert runs == [aid]
        assert sorted(results) == ["already_handled", "executed"]


def test_decide_with_run_approved_rebuilds_ctx_and_fails_without_it():
    ran: list = []
    tools = guarded_tools(ran)
    approvals, _, _ = gate(guarded={"email.send"})
    a1 = approvals.request("email.send", {"to": "ana"}, tool="send_email", description="Email ana", user="bryan")
    res = approvals.decide(a1["approval_id"], "approve", run=lambda p: tools.run_approved(p, ctx={"who": p.user}))
    assert res["status"] == "executed" and ran == [("ana", {"who": "bryan"})]
    a2 = approvals.request("email.send", {"to": "bo"}, tool="send_email", description="Email bo")
    assert approvals.decide(a2["approval_id"], "approve", run=tools.run_approved) == {
        "status": "failed", "approval_id": a2["approval_id"], "error": "TypeError"}
    assert len(ran) == 1


def test_notify_outcome_failure_does_not_undo_the_decision(caplog):
    def broken(p, s, d):
        raise OSError("down " + SENTINEL)

    approvals, store, _ = gate(notify_outcome=broken)
    aid = queued(approvals)
    assert approvals.decide(aid, "approve", run=lambda p: "ok")["status"] == "executed"
    assert store.get(aid).status == "executed" and SENTINEL not in caplog.text


@pytest.mark.parametrize("shape", SHAPES)
def test_a_failing_notify_closes_the_request_so_it_can_never_run(shape, monkeypatch, caplog):
    # A push that went out and then timed out: the model is told the tool failed, so the record must not stay
    # approvable, or a retry would leave two records for one action.
    mem = install_events(monkeypatch)
    sent = []

    def timed_out(p):
        sent.append(p.id)
        raise TimeoutError("read timed out " + SENTINEL)

    ran: list = []
    store = MemoryStore()
    approvals = Approvals(store, timed_out, guarded={"slack.dm"}, clock=Clock())
    llm = FakeLLM([Reply(calls=[Call("send_dm", {"name": "Ana", "text": SENTINEL})]), Reply("Sorry.")],
                  backend=shape)
    result = Agent(llm, guarded_tools(ran), approvals=approvals).run(USER)
    assert tool_results(shape, result.messages)[0][1] == "The tool failed (TimeoutError)."
    assert result.calls[0].ok is False and result.calls[0].approval_id is None
    [p] = store.all()
    assert p.id == sent[0] and p.status == "failed" and store.details[p.id] == "NotifyFailed"
    assert approvals.decide(p.id, "approve", run=lambda q: ran.append(q))["status"] == "already_handled"
    assert ran == []
    assert [r["status"] for r in event_records(mem, "approval")] == ["requested", "failed"]
    assert SENTINEL not in caplog.text


def test_a_failing_notify_still_raises_when_the_store_cannot_close_the_record(caplog):
    class Broken(MemoryStore):
        def claim(self, approval_id, now):
            raise OSError("store down")

    def down(p):
        raise ConnectionError("push down")

    approvals = Approvals(Broken(), down)
    with pytest.raises(ConnectionError):
        queued(approvals)
    assert "could not close approval" in caplog.text and "store down" not in caplog.text

    ttl0 = Approvals(MemoryStore(), down, ttl_s=0, clock=Clock())   # already expired: closed as expired
    with pytest.raises(ConnectionError):
        queued(ttl0)
    assert [p.status for p in ttl0.store.all()] == ["expired"]


def test_memory_store_rejects_duplicates_and_a_store_must_return_the_record():
    approvals, store, _ = gate()
    aid = queued(approvals)
    with pytest.raises(ValueError):
        store.create(store.get(aid))

    class Bad(MemoryStore):
        def claim(self, approval_id, now):
            return Claim(None, "claimed")

    bad = Approvals(Bad(), lambda p: None)
    bid = queued(bad)
    with pytest.raises(RuntimeError):
        bad.decide(bid, "approve", run=lambda p: None)


# ------------------------------------------------------------------------------------------ events and spans

def test_each_transition_emits_one_content_free_approval_event(monkeypatch):
    mem = install_events(monkeypatch)
    clock = Clock()
    approvals, _, _ = gate(clock=clock, ttl_s=100, check=lambda a, p: "no" if p.get("block") else None)
    payload = {"name": "Ana", "text": SENTINEL}
    approvals.request("slack.dm", {"block": True, "text": SENTINEL}, tool="send_dm", description="d")   # refused
    a1 = approvals.request("slack.dm", payload, tool="send_dm", description="d")["approval_id"]
    a2 = approvals.request("slack.dm", payload, tool="send_dm", description="d")["approval_id"]
    a3 = approvals.request("slack.dm", payload, tool="send_dm", description="d")["approval_id"]
    a4 = approvals.request("slack.dm", payload, tool="send_dm", description="d")["approval_id"]
    clock.t += 30
    approvals.decide(a1, "approve", run=lambda p: "ok")
    approvals.decide(a2, "reject", run=lambda p: "ok")

    def fail(p):
        raise ValueError(SENTINEL)

    approvals.decide(a3, "approve", run=fail)
    clock.t += 100
    approvals.decide(a4, "approve", run=lambda p: "ok")
    approvals.decide(a4, "approve", run=lambda p: "ok")      # already handled: no transition, no event
    recs = event_records(mem, "approval")
    assert [r["status"] for r in recs] == ["refused", "requested", "requested", "requested", "requested",
                                           "approved", "executed", "rejected", "approved", "failed", "expired"]
    assert all(r["action"] == "slack.dm" for r in recs)
    assert [r.get("seconds_to_decision") for r in recs[5:]] == [30.0, 30.0, 30.0, 30.0, 30.0, 130.0]
    assert all(set(r) <= {"event", "action", "status", "seconds_to_decision", "workload", "component",
                          "environment", "ts"} for r in recs)
    assert not any(SENTINEL in str(v) for r in recs for v in r.values())


@pytest.mark.parametrize("capture", [False, True])
def test_spans_one_step_per_run_one_tool_per_call_payloads_only_with_capture(monkeypatch, capture):
    spans = install_spans(monkeypatch, capture=capture)
    mem = install_events(monkeypatch)
    ran: list = []
    tools = guarded_tools(ran)

    @tools.tool
    def echo(text: str) -> str:
        """Echo."""
        return text

    @tools.tool
    def boom(text: str) -> str:
        """Fail."""
        raise KeyError(text)

    approvals, _, _ = gate(guarded={"slack.dm"})
    llm = FakeLLM([Reply(calls=[Call("echo", {"text": SENTINEL}), Call("boom", {"text": SENTINEL}),
                                Call("send_dm", {"name": "Ana", "text": SENTINEL})]), Reply("done")])
    Agent(llm, tools, approvals=approvals, purpose="chat").run(USER)
    finished = spans.get_finished_spans()
    steps = [s for s in finished if s.name == "agent"]
    tool_spans = [s for s in finished if s.attributes.get("langfuse.observation.type") == "tool"]
    assert len(steps) == 1 and [s.name for s in tool_spans] == ["echo", "boom", "send_dm"]
    meta = "langfuse.observation.metadata."
    assert steps[0].attributes[meta + "steps"] == 2 and steps[0].attributes[meta + "stop"] == "done"
    assert steps[0].attributes[meta + "tool_calls"] == 3 and steps[0].attributes[meta + "purpose"] == "chat"
    assert all(t.parent.span_id == steps[0].context.span_id for t in tool_spans)
    assert tool_spans[1].status.status_code.name == "ERROR"
    assert tool_spans[2].attributes[meta + "approval"] == "pending"
    for s in tool_spans:
        has = "langfuse.observation.input" in s.attributes or "langfuse.observation.output" in s.attributes
        assert has is capture
    if not capture:
        for s in finished:
            assert not any(SENTINEL in str(v) for v in s.attributes.values())
            assert not any(SENTINEL in str(e.attributes) for e in s.events)
    tool_events = event_records(mem, "tool")
    assert [(e["name"], e["status"]) for e in tool_events] == [("echo", "ok"), ("boom", "error"),
                                                               ("send_dm", "ok")]
    assert tool_events[1]["error_type"] == "ToolCallFailed"
    assert not any(SENTINEL in str(v) for e in event_records(mem) for v in e.values())


def test_an_unoffered_tool_name_stays_out_of_the_span_and_event(monkeypatch):
    # A generated name is model output: registered-but-unavailable and never-registered names alike get
    # the fixed span name. The model's error result and CallRecord keep the name it used.
    spans = install_spans(monkeypatch)
    mem = install_events(monkeypatch)
    tools = ToolRegistry()

    @tools.tool(available=lambda ctx: False)
    def calendar() -> str:
        """Calendar."""
        return "busy"

    @tools.tool
    def echo(text: str) -> str:
        """Echo."""
        return text

    llm = FakeLLM([Reply(calls=[Call(SENTINEL), Call("calendar"), Call("echo", {"text": "a"})]), Reply("ok")])
    result = Agent(llm, tools).run(USER)
    tool_spans = [s for s in spans.get_finished_spans() if s.attributes.get("langfuse.observation.type") == "tool"]
    assert [s.name for s in tool_spans] == ["unknown_tool", "unknown_tool", "echo"]
    assert [(e["name"], e["status"]) for e in event_records(mem, "tool")] == [
        ("unknown_tool", "error"), ("unknown_tool", "error"), ("echo", "ok")]
    assert not any(SENTINEL in str(v) for e in event_records(mem) for v in e.values())
    assert [c.name for c in result.calls] == [SENTINEL, "calendar", "echo"]
    assert [c for _, c, _ in tool_results("anthropic", result.messages)][:2] == [
        f"Unknown tool: {SENTINEL}.", "Unknown tool: calendar."]
