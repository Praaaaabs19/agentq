"""Phase 13 robustness tests: concurrency, memory budget, timeouts, invalidation, sandbox."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from agentq.api.app import create_app
from agentq.cache.base import CacheMeta
from agentq.cache.memory import MemoryCache
from agentq.config import Settings
from agentq.engine.adapter import SQLiteAdapter


def test_concurrent_8_agents_sharing_cache(tpch_db_path: Path, tmp_path: Path) -> None:
    """At least 8 concurrent sessions querying and sharing the cache without errors."""
    settings = Settings(db_path=tpch_db_path, log_path=tmp_path / "conc.jsonl")
    app = create_app(settings=settings)

    queries = [
        ("SELECT r_regionkey, r_name FROM region ORDER BY r_regionkey", "exact"),
        ("SELECT n_nationkey, n_name FROM nation WHERE n_regionkey = 1", "exact"),
        ("SELECT l_returnflag, COUNT(*) FROM lineitem GROUP BY l_returnflag", "explore"),
        ("SELECT c_mktsegment, AVG(c_acctbal) FROM customer GROUP BY c_mktsegment", "explore"),
    ]

    with TestClient(app) as client:
        def worker(agent_idx: int) -> list[str]:
            statuses: list[str] = []
            for sql, mode in queries:
                r = client.post(
                    "/probe",
                    json={"sql": sql, "mode": mode, "session_id": f"agent-{agent_idx}"},
                )
                assert r.status_code == 200
                data = r.json()
                statuses.append(data["status"])
            return statuses

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(worker, range(8)))

        assert len(results) == 8
        for statuses in results:
            assert all(s == "ok" for s in statuses)


def test_memory_budget_eviction_and_invalidation(test_client: TestClient) -> None:
    cache = MemoryCache(max_bytes=250, default_ttl_s=60)
    for i in range(5):
        cache.put(
            f"k{i}",
            "x" * 100,
            CacheMeta(tables=["orders"], precision="exact", size_bytes=100),
        )
    stats = cache.stats()
    assert stats["bytes"] <= 250
    assert stats["evictions"] >= 3

    # API-level invalidation after simulated write
    test_client.post("/cache/invalidate", json={})
    sql = "SELECT COUNT(*) FROM region"
    r1 = test_client.post("/probe", json={"sql": sql, "mode": "exact", "session_id": "rob-inv"})
    assert r1.json()["route"] == "exact"
    r2 = test_client.post("/probe", json={"sql": sql, "mode": "exact", "session_id": "rob-inv"})
    assert r2.json()["route"] == "cache"

    inv = test_client.post("/cache/invalidate", json={"table": "region"})
    assert inv.json()["invalidated"] >= 1
    r3 = test_client.post("/probe", json={"sql": sql, "mode": "exact", "session_id": "rob-inv"})
    assert r3.json()["route"] == "exact"


def test_timeout_behaviour_on_slow_query(test_client: TestClient) -> None:
    # Recursive CTE or cross join with tiny timeout triggers QueryTimeoutError cleanly
    slow_sql = (
        "WITH RECURSIVE cnt(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM cnt WHERE x < 5000000) "
        "SELECT SUM(x) FROM cnt"
    )
    r = test_client.post(
        "/probe",
        json={
            "sql": slow_sql,
            "mode": "exact",
            "session_id": "rob-to",
            "options": {"timeout_s": 0.01},
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "error"
    assert any(h["kind"] == "timeout" for h in data["hints"])


def test_sandbox_never_leaks_on_error_or_multiple_statements(
    test_client: TestClient, sqlite_adapter: SQLiteAdapter
) -> None:
    before_cnt = sqlite_adapter.row_count("nation")

    # Even if the SELECT fails after an INSERT/DELETE, rollback must undo everything
    r = test_client.post(
        "/probe",
        json={
            "sql": "SELECT nonexistent_col FROM nation",
            "mode": "what-if",
            "session_id": "rob-sb",
            "what_if": {"statements": ["DELETE FROM nation"]},
        },
    )
    assert r.status_code == 200
    assert r.json()["status"] == "error"
    assert sqlite_adapter.row_count("nation") == before_cnt
