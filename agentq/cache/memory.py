"""In-process LRU + TTL cache with per-table invalidation and version tracking."""

from __future__ import annotations

import sys
import threading
import time
from collections import OrderedDict
from typing import Any

from agentq.cache.base import CacheBackend, CacheEntry, CacheMeta


def _estimate_size_bytes(obj: Any) -> int:
    """Rough memory footprint estimate for Python/tabular objects."""
    if isinstance(obj, (bytes, str)):
        return len(obj)
    if isinstance(obj, (list, tuple)):
        return 64 + sum(_estimate_size_bytes(x) for x in obj[:500])
    if isinstance(obj, dict):
        return 64 + sum(
            _estimate_size_bytes(k) + _estimate_size_bytes(v)
            for k, v in list(obj.items())[:200]
        )
    return sys.getsizeof(obj)


class MemoryCache(CacheBackend):
    """Thread-safe-ish in-process OrderedDict LRU cache with TTL and byte budget."""

    def __init__(self, max_bytes: int = 256 * 1024 * 1024, default_ttl_s: float = 300.0) -> None:
        self.max_bytes = max_bytes
        self.default_ttl_s = default_ttl_s
        self._entries: OrderedDict[str, CacheEntry] = OrderedDict()
        self._table_versions: dict[str, int] = {}
        self._current_bytes = 0
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._lock = threading.RLock()

    def table_version(self, table: str) -> int:
        return self._table_versions.get(table.lower(), 0)

    def _is_expired(self, entry: CacheEntry, now: float) -> bool:
        ttl = entry.meta.ttl_s if entry.meta.ttl_s > 0 else self.default_ttl_s
        if (now - entry.meta.created_at) > ttl:
            return True
        for tbl, ver in entry.meta.table_versions.items():
            if self.table_version(tbl) != ver:
                return True
        return False

    def get(self, key: str) -> CacheEntry | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                self._misses += 1
                return None
            now = time.monotonic()
            if self._is_expired(entry, now):
                self._remove(key)
                self._misses += 1
                return None
            entry.meta.hit_count += 1
            self._entries.move_to_end(key)
            self._hits += 1
            return entry

    def put(self, key: str, value: Any, meta: CacheMeta) -> None:
        with self._lock:
            now = time.monotonic()
            if meta.created_at <= 0:
                meta.created_at = now
            if meta.ttl_s <= 0:
                meta.ttl_s = self.default_ttl_s
            if meta.size_bytes <= 0:
                meta.size_bytes = _estimate_size_bytes(value)
            if not meta.table_versions:
                meta.table_versions = {t.lower(): self.table_version(t) for t in meta.tables}

            if key in self._entries:
                self._remove(key)

            while self._entries and (self._current_bytes + meta.size_bytes > self.max_bytes):
                self._entries.popitem(last=False)
                self._evictions += 1
                self._current_bytes = sum(e.meta.size_bytes for e in self._entries.values())

            entry = CacheEntry(key=key, value=value, meta=meta)
            self._entries[key] = entry
            self._current_bytes += meta.size_bytes

    def _remove(self, key: str) -> None:
        old = self._entries.pop(key, None)
        if old is not None:
            self._current_bytes = max(0, self._current_bytes - old.meta.size_bytes)

    def invalidate(self, table: str | None = None) -> int:
        with self._lock:
            if table is None:
                count = len(self._entries)
                self._entries.clear()
                self._current_bytes = 0
                for tbl in list(self._table_versions.keys()):
                    self._table_versions[tbl] += 1
                return count

            t_lower = table.lower()
            self._table_versions[t_lower] = self._table_versions.get(t_lower, 0) + 1
            to_delete = [
                k
                for k, entry in self._entries.items()
                if t_lower in {t.lower() for t in entry.meta.tables}
            ]
            for k in to_delete:
                self._remove(k)
            return len(to_delete)

    def stats(self) -> dict[str, Any]:
        return {
            "backend": "memory",
            "entries": len(self._entries),
            "bytes": self._current_bytes,
            "max_bytes": self.max_bytes,
            "hits": self._hits,
            "misses": self._misses,
            "evictions": self._evictions,
        }
