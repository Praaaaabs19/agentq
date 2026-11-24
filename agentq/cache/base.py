"""Abstract cache interface and metadata models."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CacheMeta:
    """Metadata stored alongside a cached entry."""

    tables: list[str]
    precision: str  # "exact" | "approximate" | "fragment"
    sample_rate: float = 1.0
    size_bytes: int = 0
    created_at: float = 0.0
    ttl_s: float = 300.0
    hit_count: int = 0
    table_versions: dict[str, int] = field(default_factory=dict)


@dataclass
class CacheEntry:
    """Cached value + metadata."""

    key: str
    value: Any
    meta: CacheMeta


class CacheBackend(ABC):
    """Abstract shared cache interface (in-memory LRU+TTL or Redis)."""

    @abstractmethod
    def get(self, key: str) -> CacheEntry | None:
        """Retrieve a valid (non-expired, non-stale) entry or None."""

    @abstractmethod
    def put(self, key: str, value: Any, meta: CacheMeta) -> None:
        """Store an entry, evicting LRU entries if needed."""

    @abstractmethod
    def invalidate(self, table: str | None = None) -> int:
        """Invalidate entries touching `table`, or all entries if `table` is None."""

    @abstractmethod
    def stats(self) -> dict[str, Any]:
        """Return cache statistics (entries, bytes, hits, misses, evictions)."""

    @abstractmethod
    def table_version(self, table: str) -> int:
        """Return current monotonic data version for a table."""
