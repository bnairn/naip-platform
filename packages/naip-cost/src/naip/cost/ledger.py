"""Usage ledger with attribution (app / feature / user / run_id) and a budget guard.

Sinks: memory (tests, single process) and jsonl (local or a mounted disk). A shared sink for many serverless
instances (Postgres or similar) comes when an app needs cross-instance budgets; until then Langfuse holds the
cross-app cost view and the ledger is per process.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

from naip.cost.usage import compute_cost, normalize_usage


class BudgetExceeded(RuntimeError):
    def __init__(self, spent: float, cap: float, window: str) -> None:
        super().__init__(f"{window} spend ${spent:.2f} has reached the ${cap:.2f} cap")
        self.spent, self.cap, self.window = spent, cap, window


@dataclass
class Entry:
    ts: str
    model: str
    cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    app: str | None = None
    feature: str | None = None
    user: str | None = None
    run_id: str | None = None
    extra: dict = field(default_factory=dict)


class Ledger:
    def __init__(self, sink: str = "memory", path: str | Path | None = None, app: str | None = None) -> None:
        if sink not in ("memory", "jsonl"):
            raise ValueError("sink must be 'memory' or 'jsonl'")
        if sink == "jsonl" and not path:
            raise ValueError("the jsonl sink needs a path")
        self.sink, self.path, self.app = sink, Path(path) if path else None, app
        self._entries: list[Entry] = []
        self._lock = threading.Lock()

    def record(self, model: str, usage: Any, *, app: str | None = None, feature: str | None = None,
               user: str | None = None, run_id: str | None = None, cost_usd: float | None = None,
               **extra: Any) -> Entry:
        u = normalize_usage(usage)
        cost = float(cost_usd) if cost_usd is not None else compute_cost(model, u)
        e = Entry(datetime.now(UTC).isoformat(), model, cost, u.input_tokens, u.output_tokens,
                  u.cache_read_tokens, u.cache_write_5m_tokens + u.cache_write_1h_tokens, app or self.app, feature,
                  user, run_id, extra)
        with self._lock:
            if self.sink == "memory":
                self._entries.append(e)
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a") as f:
                    f.write(json.dumps(asdict(e)) + "\n")
        return e

    def entries(self, since: datetime | str | None = None) -> list[Entry]:
        if isinstance(since, str):
            since = datetime.fromisoformat(since if "T" in since else since + "T00:00:00+00:00")
        if since is not None and since.tzinfo is None:
            since = since.replace(tzinfo=UTC)  # entries are stamped in UTC; treat a naive bound as UTC too
        with self._lock:
            if self.sink == "memory":
                rows = list(self._entries)
            elif self.path.exists():
                rows = [Entry(**json.loads(line)) for line in self.path.read_text().splitlines() if line.strip()]
            else:
                rows = []
        return [r for r in rows if since is None or datetime.fromisoformat(r.ts) >= since]

    def spent(self, since: datetime | str | None = None, **match: Any) -> float:
        return round(sum(e.cost_usd for e in self.entries(since)
                         if all(getattr(e, k) == v for k, v in match.items())), 8)

    def summary(self, group_by: Iterable[str] = ("app", "feature"), since: datetime | str | None = None) -> list[dict]:
        keys = list(group_by)
        groups: dict[tuple, dict] = {}
        for e in self.entries(since):
            k = tuple(getattr(e, g) for g in keys)
            row = groups.setdefault(k, {**dict(zip(keys, k, strict=True)), "calls": 0, "cost_usd": 0.0,
                                        "input_tokens": 0, "output_tokens": 0})
            row["calls"] += 1
            row["cost_usd"] = round(row["cost_usd"] + e.cost_usd, 8)
            row["input_tokens"] += e.input_tokens
            row["output_tokens"] += e.output_tokens
        return sorted(groups.values(), key=lambda r: -r["cost_usd"])

    def budget(self, *, daily_usd: float | None = None, monthly_usd: float | None = None, soft_ratio: float = 0.8,
               on_soft: Callable[[float, float, str], None] | None = None, **match: Any) -> BudgetGuard:
        return BudgetGuard(self, daily_usd, monthly_usd, soft_ratio, on_soft, match)


class BudgetGuard:
    """Check before spending: raises BudgetExceeded at the hard cap, calls on_soft once per window at the soft one."""

    def __init__(self, ledger: Ledger, daily: float | None, monthly: float | None, soft_ratio: float,
                 on_soft: Callable[[float, float, str], None] | None, match: dict) -> None:
        self.ledger, self.daily, self.monthly, self.soft_ratio, self.on_soft, self.match = (
            ledger, daily, monthly, soft_ratio, on_soft, match)
        self._soft_fired: set[str] = set()

    def _windows(self, now: datetime) -> list[tuple[str, float, datetime, str]]:
        out = []
        if self.daily is not None:
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            out.append(("daily", self.daily, start, start.date().isoformat()))
        if self.monthly is not None:
            start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            out.append(("monthly", self.monthly, start, start.strftime("%Y-%m")))
        return out

    def check(self, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        for window, cap, start, key in self._windows(now):
            spent = self.ledger.spent(start, **self.match)
            if spent >= cap:
                raise BudgetExceeded(spent, cap, window)
            if self.on_soft and spent >= cap * self.soft_ratio and key not in self._soft_fired:
                self._soft_fired.add(key)
                self.on_soft(spent, cap, window)

    def __enter__(self) -> Self:
        self.check()
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def today_utc() -> datetime:
    return datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def days_ago(n: int) -> datetime:
    return today_utc() - timedelta(days=n)
