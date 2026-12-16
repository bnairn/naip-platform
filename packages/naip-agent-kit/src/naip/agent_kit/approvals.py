"""The approval gate: actions that leave the app wait for Bryan, and it fails closed.

    approvals = Approvals(MyStore(), notify=send_buttons, guarded={"slack.dm"}, always_guarded={"email.send"})
    approvals.request("slack.dm", {"name": "Ana", "text": "..."}, tool="send_dm", description="DM Ana")
    # later, after the app has authenticated the click or link:
    approvals.decide(approval_id, "approve", run=tools.run_approved)

The app owns the store (bucket, database), the transport (buttons, push links) and authentication. The kit owns
the state machine: pending -> processing (atomic claim) -> executed | failed | rejected, or pending -> expired.
A record left in `processing` by a crash stays there: the action never runs twice, and never runs at all
without a new request. If `notify` raises, `request()` closes the record as failed before re-raising, so an
action the caller was told failed can't be approved later.

Each transition emits one content-free `approval` event (naip-obs): action, status, seconds_to_decision.
Payloads are never logged, traced or put on an event.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol

from naip.obs import events

_log = logging.getLogger("naip.agent_kit")

Status = Literal["pending", "processing", "executed", "failed", "rejected", "expired"]
ClaimReason = Literal["claimed", "expired", "already_handled", "not_found"]


@dataclass
class Pending:
    id: str
    action: str
    tool: str
    payload: dict
    description: str
    user: str | None
    created_at: float
    expires_at: float
    status: Status = "pending"


@dataclass(frozen=True)
class Claim:
    # Set when this call changed the record: "claimed" (now processing) or "expired" (now expired).
    pending: Pending | None
    reason: ClaimReason


class ApprovalStore(Protocol):
    def create(self, pending: Pending) -> None: ...

    def claim(self, approval_id: str, now: float) -> Claim:
        """Atomically: pending and unexpired -> processing ("claimed"); pending and expired -> expired
        ("expired"); any other status -> "already_handled"; unknown id -> "not_found"."""
        ...

    def finish(self, approval_id: str, status: str, detail: str) -> None: ...


class MemoryStore:
    """An ApprovalStore in a dict behind a lock: tests and local runs. Not shared between processes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, Pending] = {}
        self.details: dict[str, str] = {}

    def create(self, pending: Pending) -> None:
        with self._lock:
            if pending.id in self._items:
                raise ValueError(f"approval {pending.id!r} already exists")
            self._items[pending.id] = replace(pending)

    def claim(self, approval_id: str, now: float) -> Claim:
        with self._lock:
            p = self._items.get(approval_id)
            if p is None:
                return Claim(None, "not_found")
            if p.status != "pending":
                return Claim(None, "already_handled")
            p.status = "expired" if now >= p.expires_at else "processing"
            return Claim(replace(p), "expired" if p.status == "expired" else "claimed")

    def finish(self, approval_id: str, status: str, detail: str) -> None:
        with self._lock:
            self._items[approval_id].status = status  # type: ignore[assignment]
            self.details[approval_id] = detail

    def get(self, approval_id: str) -> Pending | None:
        with self._lock:
            p = self._items.get(approval_id)
            return replace(p) if p else None

    def all(self) -> list[Pending]:
        with self._lock:
            return [replace(p) for p in self._items.values()]


def _event(action: str, status: str, seconds_to_decision: float | None = None) -> None:
    events.emit("approval", action=action, status=status,
                seconds_to_decision=round(seconds_to_decision, 3) if seconds_to_decision is not None else None)


class Approvals:
    def __init__(self, store: ApprovalStore, notify: Callable[[Pending], None], *,
                 guarded: Iterable[str] = (), always_guarded: Iterable[str] = (),
                 check: Callable[[str, dict], str | None] | None = None,
                 notify_outcome: Callable[[Pending, str, str], None] | None = None,
                 ttl_s: int = 24 * 3600, clock: Callable[[], float] = time.time) -> None:
        self.store, self.notify, self.check, self.notify_outcome = store, notify, check, notify_outcome
        self.guarded, self.always_guarded = frozenset(guarded), frozenset(always_guarded)
        self.ttl_s, self.clock = ttl_s, clock

    def needs_approval(self, action: str) -> bool:
        return action in self.guarded or action in self.always_guarded

    def request(self, action: str, payload: dict, *, tool: str, description: str,
                user: str | None = None) -> dict:
        """Queue an action for approval. Returns {"status": "pending_approval", "approval_id", "expires_at"} or
        {"status": "refused", "reason"} when the app's `check` gives a reason (then nothing is stored).

        If `notify` raises, the record is closed as failed (detail "NotifyFailed") before the exception is
        re-raised, so a later `decide()` returns already_handled and the action never runs. The caller (the
        agent loop) reports the tool as failed, which matches what the store allows."""
        if self.check is not None:
            reason = self.check(action, payload)
            if reason:
                _event(action, "refused")
                return {"status": "refused", "reason": reason}
        now = self.clock()
        pending = Pending(id=secrets.token_urlsafe(16), action=action, tool=tool, payload=dict(payload),
                          description=description, user=user, created_at=now, expires_at=now + self.ttl_s)
        self.store.create(pending)
        _event(action, "requested")
        try:
            self.notify(pending)
        except Exception as e:
            self._close_unnotified(pending, type(e).__name__)
            raise
        return {"status": "pending_approval", "approval_id": pending.id, "expires_at": pending.expires_at}

    def decide(self, approval_id: str, decision: Literal["approve", "reject"],
               run: Callable[[Pending], Any]) -> dict:
        """Apply a decision the app has already authenticated. Runs the action at most once.

        Returns {"status": ...}: executed (with "result"), failed (with "error", the exception type), rejected,
        expired, already_handled or not_found."""
        if decision not in ("approve", "reject"):
            raise ValueError(f"decision must be 'approve' or 'reject', not {decision!r}")
        now = self.clock()
        claim = self.store.claim(approval_id, now)
        if claim.reason in ("not_found", "already_handled"):
            return {"status": claim.reason, "approval_id": approval_id}
        p = claim.pending
        if p is None:   # a store that claimed without returning the record: fail closed
            raise RuntimeError(f"store returned {claim.reason!r} without the record")
        waited = now - p.created_at
        if claim.reason == "expired":
            _event(p.action, "expired", waited)
            self._outcome(p, "expired", "")
            return {"status": "expired", "approval_id": approval_id}
        if decision == "reject":
            self.store.finish(approval_id, "rejected", "")
            _event(p.action, "rejected", waited)
            self._outcome(p, "rejected", "")
            return {"status": "rejected", "approval_id": approval_id}
        _event(p.action, "approved", waited)
        try:
            result = run(p)
        except Exception as e:  # noqa: BLE001 - any failure is recorded as failed, by type only
            detail = type(e).__name__
            self.store.finish(approval_id, "failed", detail)
            _log.warning("approved action %s failed (%s)", p.action, detail)
            _event(p.action, "failed", waited)
            self._outcome(p, "failed", detail)
            return {"status": "failed", "approval_id": approval_id, "error": detail}
        self.store.finish(approval_id, "executed", "")
        _event(p.action, "executed", waited)
        self._outcome(p, "executed", "")
        return {"status": "executed", "approval_id": approval_id, "result": result}

    def _close_unnotified(self, pending: Pending, kind: str) -> None:
        """`notify` raised: close the record as failed so it can never be approved. The notice may still have
        reached Bryan (a post that timed out on the response); its buttons then get already_handled."""
        _log.warning("approval notify for %s failed (%s); the request is closed", pending.action, kind)
        try:
            claim = self.store.claim(pending.id, self.clock())
            if claim.reason == "claimed":
                self.store.finish(pending.id, "failed", "NotifyFailed")
        except Exception as e:  # noqa: BLE001 - keep the notify error; the store error is logged by type
            _log.warning("could not close approval for %s (%s)", pending.action, type(e).__name__)
            return
        if claim.reason == "claimed":
            _event(pending.action, "failed")
        elif claim.reason == "expired":
            _event(pending.action, "expired")

    def _outcome(self, pending: Pending, status: str, detail: str) -> None:
        if self.notify_outcome is None:
            return
        try:
            self.notify_outcome(pending, status, detail)
        except Exception as e:  # noqa: BLE001 - the decision is recorded; a failed notice mustn't undo it
            _log.warning("notify_outcome failed for %s (%s)", pending.action, type(e).__name__)
