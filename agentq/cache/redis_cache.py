"""Optional Redis cache backend implementing CacheBackend."""

from __future__ import annotations

import pickle
import time
from typing import Any

from agentq.cache.base import CacheBackend, CacheEntry, CacheMeta


class RedisCache(CacheBackend):
    """Redis-backed CacheBackend (requires optional `redis` package)."""

    def __init__(self, redis_url: str, default_ttl_s: float = 300.0) -> None:
        try:
            import redis  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "RedisCache requires the `redis` extra: `uv sync --extra redis`"
            ) from exc

        self._client = redis.Redis.from_url(redis_url)
        self.default_ttl_s = default_ttl_s
        self._hits = 0
        self._misses = 0

    def table_version(self, table: str) -> int:
        val = self._client.get(f"agentq:ver:{table.lower()}")
        return int(val) if val is not None else 0

    def get(self, key: str) -> CacheEntry | None:
        raw = self._client.get(f"agentq:entry:{key}")
        if raw is None:
            self._misses += 1
            return None
        entry: CacheEntry = pickle.loads(raw)
        for tbl, ver in entry.meta.table_versions.items():
            if self.table_version(tbl) != ver:
                self._client.delete(f"agentq:entry:{key}")
                self._misses += 1
                return None
        entry.meta.hit_count += 1
        self._hits += 1
        return entry

    def put(self, key: str, value: Any, meta: CacheMeta) -> None:
        if meta.created_at <= 0:
            meta.created_at = time.monotonic()
        if meta.ttl_s <= 0:
            meta.ttl_s = self.default_ttl_s
        if not meta.table_versions:
            meta.table_versions = {t.lower(): self.table_version(t) for t in meta.tables}
        entry = CacheEntry(key=key, value=value, meta=meta)
        payload = pickle.dumps(entry)
        self._client.setex(f"agentq:entry:{key}", int(max(1, meta.ttl_s)), payload)
        for tbl in meta.tables:
            self._client.sadd(f"agentq:tblkeys:{tbl.lower()}", key)

    def invalidate(self, table: str | None = None) -> int:
        if table is None:
            keys = list(self._client.scan_iter("agentq:entry:*"))
            if keys:
                self._client.delete(*keys)
            return len(keys)
        t_lower = table.lower()
        self._client.incr(f"agentq:ver:{t_lower}")
        tbl_set = f"agentq:tblkeys:{t_lower}"
        members = list(self._client.smembers(tbl_set))
        if members:
            entry_keys = [f"agentq:entry:{m.decode('utf-8')}" for m in members]
            self._client.delete(*entry_keys)
            self._client.delete(tbl_set)
        return len(members)

    def stats(self) -> dict[str, Any]:
        return {
            "backend": "redis",
            "hits": self._hits,
            "misses": self._misses,
        }
