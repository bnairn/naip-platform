from __future__ import annotations

import logging
from collections.abc import Callable

from naip.agent_kit.approvals import Approvals, MemoryStore, Pending
from naip.slack import SlackInteractions
from naip.slack.testing import FakeSlackApi, signed_request

SECRET = "test-secret"
NOW = 1_700_000_000.0
USER = "U-test"
TEAM = "T-test"


class Clock:
    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Runner:
    """A run_after that records the work; `run_all()` runs it inline."""

    def __init__(self) -> None:
        self.work: list[Callable[[], None]] = []

    def __call__(self, work: Callable[[], None]) -> None:
        self.work.append(work)

    def run_all(self) -> None:
        while self.work:
            self.work.pop(0)()


def inline(work: Callable[[], None]) -> None:
    work()


def make(api: FakeSlackApi | None = None, *, clock: Clock | None = None, run_after=inline,
         allowed_users=frozenset({USER}), **kw) -> SlackInteractions:
    return SlackInteractions(signing_secret=SECRET, allowed_users=allowed_users, api=api or FakeSlackApi(),
                             run_after=run_after, clock=clock or Clock(), **kw)


def signed(payload: dict, **kw) -> tuple[dict[str, str], bytes]:
    kw.setdefault("timestamp", NOW)
    return signed_request(payload, **kw)


def approvals_with(store: MemoryStore | None = None, clock: Clock | None = None,
                   notified: list[Pending] | None = None, ttl_s: int = 600) -> tuple[Approvals, MemoryStore]:
    store = store or MemoryStore()
    sink = notified if notified is not None else []
    return Approvals(store, notify=sink.append, guarded={"payments.send"}, ttl_s=ttl_s,
                     clock=clock or Clock()), store


def request_payment(approvals: Approvals, payload: dict | None = None, description: str = "Pay Ana $10") -> str:
    out = approvals.request("payments.send", payload or {"to": "ana", "amount": 10}, tool="pay",
                            description=description)
    return out["approval_id"]


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        parts = []
        for r in self.records:
            parts.append(r.getMessage())
            parts.append(repr(r.args))
            if r.exc_info:
                parts.append(logging.Formatter().formatException(r.exc_info))
        return "\n".join(parts)
