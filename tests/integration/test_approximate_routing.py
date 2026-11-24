"""Phase 4 integration tests: approximate routing, CIs, and exactness fallbacks."""

from fastapi.testclient import TestClient


def test_explore_mode_uses_sample_and_returns_cis(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    sql = (
        "SELECT l_returnflag, COUNT(*) AS cnt, AVG(l_quantity) AS avg_qty, "
        "SUM(l_extendedprice) AS total_price "
        "FROM lineitem GROUP BY l_returnflag ORDER BY l_returnflag"
    )
    r_exp = test_client.post(
        "/probe", json={"sql": sql, "mode": "explore", "session_id": "p4-approx"}
    )
    assert r_exp.status_code == 200
    d_exp = r_exp.json()
    assert d_exp["status"] == "ok"
    assert d_exp["route"] == "sample"
    assert d_exp["label"] == "approximate"
    assert d_exp["approximation"] is not None
    assert d_exp["approximation"]["sample_rate"] == 0.05
    assert "cnt" in d_exp["approximation"]["ci_95"]
    assert "avg_qty" in d_exp["approximation"]["ci_95"]
    assert "total_price" in d_exp["approximation"]["ci_95"]

    # Exact mode must NEVER be served from approximate cache
    r_ex = test_client.post(
        "/probe", json={"sql": sql, "mode": "exact", "session_id": "p4-approx"}
    )
    assert r_ex.status_code == 200
    d_ex = r_ex.json()
    assert d_ex["route"] == "exact"
    assert d_ex["label"] == "exact"

    # Compare approximate vs exact accuracy (within 10% for large groups)
    for row_a, row_e in zip(d_exp["result"]["rows"], d_ex["result"]["rows"], strict=True):
        assert row_a[0] == row_e[0]
        rel_err = abs(row_a[1] - row_e[1]) / row_e[1]
        assert rel_err < 0.10


def test_explore_fallbacks_to_exact(test_client: TestClient) -> None:
    test_client.post("/cache/invalidate", json={})

    # Tiny table -> exact
    r_small = test_client.post(
        "/probe",
        json={"sql": "SELECT COUNT(*) FROM nation", "mode": "explore", "session_id": "p4-fb"},
    )
    assert r_small.json()["route"] == "exact"
    assert r_small.json()["label"] == "exact"

    # MIN/MAX -> exact
    r_minmax = test_client.post(
        "/probe",
        json={
            "sql": "SELECT MIN(l_extendedprice), MAX(l_extendedprice) FROM lineitem",
            "mode": "explore",
            "session_id": "p4-fb",
        },
    )
    assert r_minmax.json()["route"] == "exact"

    # DISTINCT -> exact
    r_dist = test_client.post(
        "/probe",
        json={
            "sql": "SELECT DISTINCT l_shipmode FROM lineitem",
            "mode": "explore",
            "session_id": "p4-fb",
        },
    )
    assert r_dist.json()["route"] == "exact"
