"""Vector caches keyed by a hash. None of them stores the input text.

    MemoryCache(maxsize=10_000)        # the default: a thread-safe LRU in this process
    SqliteCache("cache/emb.sqlite")    # a file that survives restarts, for batch jobs (standard library sqlite3)
    NoCache()                          # turns caching off

The key is built by ``cache_key()``: the SHA-256 hex digest of the JSON list
``[provider.cache_id, model, dimensions, input_type, text]``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from array import array
from collections import OrderedDict
from pathlib import Path
from typing import Protocol, Self, runtime_checkable


def cache_key(cache_id: str, model: str, dimensions: int | None, input_type: str | None, text: str) -> str:
    """One JSON list, so two different field tuples can't produce the same bytes ("a"+"bc" vs "ab"+"c")."""
    raw = json.dumps([cache_id, model, dimensions, input_type, text], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@runtime_checkable
class Cache(Protocol):
    def get_many(self, keys: list[str]) -> dict[str, list[float]]: ...
    def put_many(self, items: dict[str, list[float]]) -> None: ...


class NoCache:
    def get_many(self, keys: list[str]) -> dict[str, list[float]]:
        return {}

    def put_many(self, items: dict[str, list[float]]) -> None:
        return None


class MemoryCache:
    """A thread-safe LRU of up to ``maxsize`` vectors."""

    def __init__(self, maxsize: int = 10_000) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        self.maxsize = maxsize
        self._data: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._data)

    def get_many(self, keys: list[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        with self._lock:
            for key in keys:
                vec = self._data.get(key)
                if vec is not None:
                    self._data.move_to_end(key)
                    found[key] = list(vec)
        return found

    def put_many(self, items: dict[str, list[float]]) -> None:
        with self._lock:
            for key, vec in items.items():
                self._data[key] = tuple(vec)
                self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)


class SqliteCache:
    """One table, ``embeddings(key TEXT PRIMARY KEY, vector BLOB)``; vectors are float64 arrays."""

    _CHUNK = 500   # keys per SELECT, under SQLite's bound-parameter limit

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        with self._lock, self._conn:
            self._conn.execute("CREATE TABLE IF NOT EXISTS embeddings (key TEXT PRIMARY KEY, vector BLOB NOT NULL)")

    def get_many(self, keys: list[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        with self._lock:
            for i in range(0, len(keys), self._CHUNK):
                chunk = keys[i:i + self._CHUNK]
                marks = ",".join("?" * len(chunk))
                for key, blob in self._conn.execute(
                        f"SELECT key, vector FROM embeddings WHERE key IN ({marks})", chunk):
                    found[key] = array("d", blob).tolist()
        return found

    def put_many(self, items: dict[str, list[float]]) -> None:
        if not items:
            return
        rows = [(key, array("d", vec).tobytes()) for key, vec in items.items()]
        with self._lock, self._conn:
            self._conn.executemany("INSERT OR REPLACE INTO embeddings (key, vector) VALUES (?, ?)", rows)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def from_spec(spec: str) -> Cache:
    """``memory`` | ``none`` | ``sqlite:<path>`` (the ``NAIP_EMBED_CACHE`` format)."""
    value = spec.strip()
    if value.lower() == "memory":
        return MemoryCache()
    if value.lower() == "none":
        return NoCache()
    if value.lower().startswith("sqlite:") and value[len("sqlite:"):].strip():
        return SqliteCache(value[len("sqlite:"):].strip())
    raise ValueError(f"NAIP_EMBED_CACHE={spec!r}: expected memory, none or sqlite:<path>")
