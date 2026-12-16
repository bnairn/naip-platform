"""Vector caches keyed by a hash. None of them stores the input text.

    MemoryCache()                      # the default: a thread-safe LRU in this process, at most 32 MiB
    SqliteCache("cache/emb.sqlite")    # a file that survives restarts, for batch jobs (standard library sqlite3)
    NoCache()                          # turns caching off

MemoryCache stores each vector as an ``array('d')`` (8 bytes per value). With its key and dict entry a
1536-dimension vector costs about 12.7 KB measured (12.9 KB as the cache estimates it), so the default bound,
``max_bytes=32 MiB`` (and at most ``maxsize=10_000`` vectors), holds about 2,600 of them, or about 1,300 at
3072 dimensions. In 0.1.0 it stored tuples of floats, about 49 KB per 1536-dimension vector, and a full
default cache could reach about 490 MB.

The key is built by ``cache_key()``: the SHA-256 hex digest of the JSON list
``[provider.cache_id, model, dimensions, input_type, text]``.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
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


DEFAULT_MAX_BYTES = 32 * 1024 * 1024
# The OrderedDict's slots and links and the (array, size) tuple, on top of the key and array objects. Set from
# tracemalloc on CPython 3.13 with some margin, so the estimate errs high (see the test for issue #94).
_ENTRY_OVERHEAD = 384


def _entry_bytes(key: str, vec: array) -> int:
    return sys.getsizeof(key) + sys.getsizeof(vec) + _ENTRY_OVERHEAD


class MemoryCache:
    """A thread-safe LRU, bounded by ``maxsize`` vectors and by ``max_bytes`` of estimated memory.

    Each entry is estimated as the key and ``array('d')`` objects plus a fixed overhead; ``nbytes`` is the
    running total. Eviction drops the least recently used entries until both bounds hold, so a vector
    bigger than ``max_bytes`` on its own isn't kept. Values come back as ``list[float]``, unchanged.
    ``max_bytes=None`` bounds by ``maxsize`` alone.
    """

    def __init__(self, maxsize: int = 10_000, max_bytes: int | None = DEFAULT_MAX_BYTES) -> None:
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        if max_bytes is not None and max_bytes < 1:
            raise ValueError("max_bytes must be at least 1, or None")
        self.maxsize = maxsize
        self.max_bytes = max_bytes
        self.nbytes = 0   # estimated bytes held, the figure max_bytes bounds
        self._data: OrderedDict[str, tuple[array, int]] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._data)

    def get_many(self, keys: list[str]) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        with self._lock:
            for key in keys:
                entry = self._data.get(key)
                if entry is not None:
                    self._data.move_to_end(key)
                    found[key] = entry[0].tolist()
        return found

    def put_many(self, items: dict[str, list[float]]) -> None:
        with self._lock:
            for key, vec in items.items():
                arr = array("d", vec)
                size = _entry_bytes(key, arr)
                old = self._data.get(key)
                if old is not None:
                    self.nbytes -= old[1]
                self._data[key] = (arr, size)
                self._data.move_to_end(key)
                self.nbytes += size
            # A single vector bigger than max_bytes is evicted at once: the cache never exceeds the bound.
            while self._data and (len(self._data) > self.maxsize
                                  or (self.max_bytes is not None and self.nbytes > self.max_bytes)):
                self.nbytes -= self._data.popitem(last=False)[1][1]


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
