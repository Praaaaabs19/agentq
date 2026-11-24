"""Phase 5 integration tests: join-subtree reuse (worked example step 3) and subsumption."""

from fastapi.testclient import TestClient


def test_join_fragment_reuse_worked_example_step3(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    base_sql = (
        "SELECT n.n_name, "
        "AVG(julianday(l.l_receiptdate) - julianday(l.l_commitdate)) AS avg_delay "
        "FROM lineitem l "
        "JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "GROUP BY n.n_name ORDER BY avg_delay DESC"
    )
    r2 = test_client.post(
        "/probe", json={"sql": base_sql, "mode": "explore", "session_id": "p5-join"}
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["route"] == "sample"
    assert d2["label"] == "approximate"
    assert d2["cost"]["db_queries"] == 1

    # Three variations with different filters must reuse the cached join fragment!
    filters = [
        "l.l_shipmode = 'AIR'",
        "l.l_returnflag = 'R'",
        "l.l_shipdate >= '1995-01-01'",
    ]
    for flt in filters:
        var_sql = (
            "SELECT n.n_name, "
            "AVG(julianday(l.l_receiptdate) - julianday(l.l_commitdate)) AS avg_delay "
            "FROM lineitem l "
            "JOIN orders o ON l.l_orderkey = o.o_orderkey "
            "JOIN customer c ON o.o_custkey = c.c_custkey "
            "JOIN nation n ON c.c_nationkey = n.n_nationkey "
            f"WHERE {flt} "
            "GROUP BY n.n_name ORDER BY avg_delay DESC"
        )
        rv = test_client.post(
            "/probe", json={"sql": var_sql, "mode": "explore", "session_id": "p5-join"}
        )
        assert rv.status_code == 200
        dv = rv.json()
        assert dv["route"] == "partial-cache"
        assert dv["label"] == "cached-approximate"
        assert dv["cost"]["db_queries"] == 0
        assert dv["result"]["row_count"] > 0


def test_filter_subsumption_exact_match_rows(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    r1 = test_client.post(
        "/probe",
        json={
            "sql": "SELECT n_nationkey, n_name, n_regionkey FROM nation WHERE n_regionkey >= 1",
            "mode": "exact",
            "session_id": "p5-sub",
        },
    )
    assert r1.json()["route"] == "exact"

    r2 = test_client.post(
        "/probe",
        json={
            "sql": (
                "SELECT n_nationkey, n_name FROM nation "
                "WHERE n_regionkey >= 2 ORDER BY n_nationkey"
            ),
            "mode": "exact",
            "session_id": "p5-sub",
        },
    )
    d2 = r2.json()
    assert d2["route"] == "partial-cache"
    assert d2["label"] == "cached-exact"
    assert d2["cost"]["db_queries"] == 0

    # Verify exact row equivalence by invalidating and running directly
    test_client.post("/cache/invalidate", json={})
    r_direct = test_client.post(
        "/probe",
        json={
            "sql": (
                "SELECT n_nationkey, n_name FROM nation "
                "WHERE n_regionkey >= 2 ORDER BY n_nationkey"
            ),
            "mode": "exact",
            "session_id": "p5-sub",
        },
    )
    assert d2["result"]["rows"] == r_direct.json()["result"]["rows"]
