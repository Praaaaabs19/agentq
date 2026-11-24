"""Phase 3 unit tests: sqlglot normalization/fingerprinting and MemoryCache LRU/TTL/invalidation."""

import time

from agentq.cache.base import CacheMeta
from agentq.cache.memory import MemoryCache
from agentq.planner.parser import parse_and_normalize


def test_normalization_equivalent_queries_same_hash() -> None:
    q1 = parse_and_normalize(
        "SELECT R_NAME FROM REGION WHERE R_REGIONKEY = 1 AND R_NAME = 'AFRICA'"
    )
    q2 = parse_and_normalize(
        "select r_name from region where r_name = 'AFRICA' and 1 = r_regionkey"
    )
    assert q1.query_hash == q2.query_hash
    assert q1.shape_hash == q2.shape_hash


def test_normalization_different_literals_same_shape_different_query_hash() -> None:
    q1 = parse_and_normalize("SELECT r_name FROM region WHERE r_regionkey = 1")
    q2 = parse_and_normalize("SELECT r_name FROM region WHERE r_regionkey = 2")
    assert q1.query_hash != q2.query_hash
    assert q1.shape_hash == q2.shape_hash


def test_memory_cache_lru_eviction() -> None:
    cache = MemoryCache(max_bytes=200, default_ttl_s=60)
    cache.put("k1", "x" * 90, CacheMeta(tables=["t1"], precision="exact", size_bytes=90))
    cache.put("k2", "y" * 90, CacheMeta(tables=["t1"], precision="exact", size_bytes=90))
    # Touch k1 so k2 becomes LRU
    assert cache.get("k1") is not None
    # Adding k3 should evict k2
    cache.put("k3", "z" * 90, CacheMeta(tables=["t1"], precision="exact", size_bytes=90))
    assert cache.get("k2") is None
    assert cache.get("k1") is not None
    assert cache.get("k3") is not None


def test_memory_cache_ttl_and_invalidation() -> None:
    cache = MemoryCache(max_bytes=10_000, default_ttl_s=0.05)
    cache.put("k1", [1, 2], CacheMeta(tables=["orders"], precision="exact", ttl_s=0.05))
    assert cache.get("k1") is not None
    time.sleep(0.07)
    assert cache.get("k1") is None

    cache.put("k2", [3, 4], CacheMeta(tables=["orders", "lineitem"], precision="exact", ttl_s=60))
    cache.put("k3", [5, 6], CacheMeta(tables=["region"], precision="exact", ttl_s=60))
    removed = cache.invalidate("orders")
    assert removed == 1
    assert cache.get("k2") is None
    assert cache.get("k3") is not None
