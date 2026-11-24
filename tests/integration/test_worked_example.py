"""Phase 7 integration test: full 6-step worked example (§7)."""

from fastapi.testclient import TestClient


def test_worked_example_end_to_end(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    # Step 1: Schema question -> schema facts, 0 DB queries
    s1 = test_client.post(
        "/probe",
        json={
            "sql": "",
            "intent": "Which tables relate to deliveries/shipping?",
            "mode": "explore",
            "session_id": "worked-ex",
        },
    ).json()
    assert s1["status"] == "ok"
    assert s1["route"] == "schema"
    assert s1["label"] == "schema"
    assert s1["cost"]["db_queries"] == 0

    # Step 2: Average delay per nation (explore) -> 5% sample, CIs present
    base_sql = (
        "SELECT n.n_name, "
        "AVG(julianday(l.l_receiptdate) - julianday(l.l_commitdate)) AS avg_delay "
        "FROM lineitem l "
        "JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "GROUP BY n.n_name ORDER BY avg_delay DESC"
    )
    s2 = test_client.post(
        "/probe", json={"sql": base_sql, "mode": "explore", "session_id": "worked-ex"}
    ).json()
    assert s2["status"] == "ok"
    assert s2["route"] == "sample"
    assert s2["label"] == "approximate"
    assert s2["cost"]["db_queries"] == 1
    assert s2["approximation"] is not None
    assert "avg_delay" in s2["approximation"]["ci_95"]

    # Step 3: Three variations with different filters -> partial-cache, 0 DB queries
    for flt in ["l.l_shipmode = 'AIR'", "l.l_returnflag = 'R'", "l.l_shipdate >= '1995-01-01'"]:
        var_sql = (
            "SELECT n.n_name, "
            "AVG(julianday(l.l_receiptdate) - julianday(l.l_commitdate)) AS avg_delay "
            "FROM lineitem l "
            "JOIN orders o ON l.l_orderkey = o.o_orderkey "
            "JOIN customer c ON o.o_custkey = c.c_custkey "
            "JOIN nation n ON c.c_nationkey = n.n_nationkey "
            f"WHERE {flt} GROUP BY n.n_name ORDER BY avg_delay DESC"
        )
        s3 = test_client.post(
            "/probe", json={"sql": var_sql, "mode": "explore", "session_id": "worked-ex"}
        ).json()
        assert s3["status"] == "ok"
        assert s3["route"] == "partial-cache"
        assert s3["cost"]["db_queries"] == 0

    # Step 4: What-if delays over 2 days count as late -> sandbox
    s4 = test_client.post(
        "/probe",
        json={
            "sql": (
                "SELECT COUNT(*) FROM agentq_lineitem_s05 "
                "WHERE (julianday(l_receiptdate) - julianday(l_commitdate)) > 2"
            ),
            "mode": "what-if",
            "session_id": "worked-ex",
            "what_if": {
                "statements": [
                    "UPDATE agentq_lineitem_s05 SET l_receiptdate = date(l_receiptdate, '+1 days')"
                ]
            },
        },
    ).json()
    assert s4["status"] == "ok"
    assert s4["route"] == "sandbox"
    assert s4["label"] == "sandbox"

    # Step 5: Final check query (exact) -> exact once, then cache hit
    final_sql = (
        "SELECT n.n_name, COUNT(*) AS late_cnt "
        "FROM lineitem l "
        "JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "WHERE julianday(l.l_receiptdate) - julianday(l.l_commitdate) > 0 "
        "GROUP BY n.n_name ORDER BY late_cnt DESC LIMIT 5"
    )
    s5a = test_client.post(
        "/probe", json={"sql": final_sql, "mode": "exact", "session_id": "worked-ex"}
    ).json()
    assert s5a["route"] == "exact"
    assert s5a["label"] == "exact"
    assert s5a["cost"]["db_queries"] == 1

    s5b = test_client.post(
        "/probe", json={"sql": final_sql, "mode": "exact", "session_id": "worked-ex"}
    ).json()
    assert s5b["route"] == "cache"
    assert s5b["label"] == "cached-exact"
    assert s5b["cost"]["db_queries"] == 0

    # Step 6: Misspelt column -> did_you_mean hint
    s6 = test_client.post(
        "/probe",
        json={
            "sql": "SELECT COUNT(*) FROM lineitem WHERE l_recieptdate > '1995-01-01'",
            "mode": "exact",
            "session_id": "worked-ex",
        },
    ).json()
    assert s6["status"] == "error"
    assert any(
        h["kind"] == "did_you_mean" and h["suggestion"] == "l_receiptdate"
        for h in s6["hints"]
    )
