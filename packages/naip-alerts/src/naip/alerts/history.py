"""Alert history. Memory for tests; append-only JSONL so a container restart still has the log."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from naip.alerts.model import AlertRecord, _aware


def _parse_dt(value: datetime | str) -> datetime:
    if isinstance(value, datetime):
        return _aware(value)
    return _aware(datetime.fromisoformat(value))


def _select(rows: list[AlertRecord], *, limit: int | None, key: str | None, since: datetime | str | None,
            suppressed: bool | None) -> list[AlertRecord]:
    if key is not None:
        rows = [row for row in rows if row.key == key]
    if since is not None:
        start = _parse_dt(since)
        rows = [row for row in rows if _parse_dt(row.created_at) >= start]
    if suppressed is not None:
        rows = [row for row in rows if row.suppressed is suppressed]
    if limit is not None:
        if limit <= 0:
            return []
        rows = rows[-limit:]
    return rows


def _parse_jsonl(text: str, path: Path) -> list[AlertRecord]:
    rows: list[AlertRecord] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{number}: invalid JSON") from exc
        if not isinstance(data, dict):
            raise TypeError(f"{path}:{number}: alert history row must be an object")
        rows.append(AlertRecord.from_dict(data))
    return rows


@runtime_checkable
class HistoryStore(Protocol):
    """Append-only alert log. ``recent`` returns matches in chronological order, oldest first."""

    def append(self, record: AlertRecord) -> None: ...

    def recent(self, limit: int | None = 50, *, key: str | None = None, since: datetime | str | None = None,
               suppressed: bool | None = None) -> list[AlertRecord]: ...


class InMemoryHistoryStore:
    def __init__(self) -> None:
        self._rows: list[AlertRecord] = []
        self._lock = threading.Lock()

    def append(self, record: AlertRecord) -> None:
        with self._lock:
            self._rows.append(record)

    def recent(self, limit: int | None = 50, *, key: str | None = None, since: datetime | str | None = None,
               suppressed: bool | None = None) -> list[AlertRecord]:
        with self._lock:
            rows = list(self._rows)
        return _select(rows, limit=limit, key=key, since=since, suppressed=suppressed)


class JsonlHistoryStore:
    """One JSON object per line. A new process that opens the same path sees the old rows."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, record: AlertRecord) -> None:
        line = json.dumps(record.to_dict(), ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()

    def _read(self) -> list[AlertRecord]:
        with self._lock:
            if not self.path.exists():
                return []
            text = self.path.read_text(encoding="utf-8")
        return _parse_jsonl(text, self.path)

    def recent(self, limit: int | None = 50, *, key: str | None = None, since: datetime | str | None = None,
               suppressed: bool | None = None) -> list[AlertRecord]:
        return _select(self._read(), limit=limit, key=key, since=since, suppressed=suppressed)
