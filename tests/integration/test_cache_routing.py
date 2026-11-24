"""Phase 3 integration tests: full-query cache hits, schema questions, invalidation."""

from fastapi.testclient import TestClient


def test_full_query_cache_hit_and_invalidation(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    sql = "SELECT n_nationkey, n_name FROM nation WHERE n_regionkey = 1 ORDER BY n_nationkey"
    r1 = test_client.post("/probe", json={"sql": sql, "mode": "exact", "session_id": "p3-cache"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["route"] == "exact"
    assert d1["label"] == "exact"
    assert d1["cost"]["db_queries"] == 1

    # Equivalent query with reordered predicates & uppercase should hit cache
    sql_equiv = "select n_nationkey, n_name from NATION where 1 = n_regionkey order by n_nationkey"
    r2 = test_client.post(
        "/probe", json={"sql": sql_equiv, "mode": "explore", "session_id": "p3-cache"}
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["route"] == "cache"
    assert d2["label"] == "cached-exact"
    assert d2["cost"]["db_queries"] == 0
    assert d2["result"]["rows"] == d1["result"]["rows"]

    # Invalidate nation and verify next call goes to DB
    inv = test_client.post("/cache/invalidate", json={"table": "nation"})
    assert inv.status_code == 200
    assert inv.json()["invalidated"] >= 1

    r3 = test_client.post("/probe", json={"sql": sql, "mode": "exact", "session_id": "p3-cache"})
    assert r3.json()["route"] == "exact"
    assert r3.json()["cost"]["db_queries"] == 1


def test_schema_question_zero_db_queries(test_client: TestClient) -> None:
    r = test_client.post(
        "/probe",
        json={
            "sql": "",
            "intent": "Which tables relate to deliveries and shipping?",
            "mode": "explore",
            "session_id": "p3-schema",
        },
    )
    assert r.status_code == 200
    data = r.json()
    assert data["route"] == "schema"
    assert data["label"] == "schema"
    assert data["cost"]["db_queries"] == 0
    table_names = [row[0] for row in data["result"]["rows"]]
    assert "lineitem" in table_names
