"""Phase 2 integration tests: /probe exact mode, row cap, /explain, and /metrics."""

from fastapi.testclient import TestClient


def test_probe_exact_and_row_cap(test_client: TestClient) -> None:
    resp = test_client.post(
        "/probe",
        json={
            "sql": "SELECT r_regionkey, r_name FROM region ORDER BY r_regionkey",
            "mode": "exact",
            "session_id": "p2-test",
            "options": {"max_rows": 3},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["label"] == "exact"
    assert data["route"] == "exact"
    assert data["result"]["columns"] == ["r_regionkey", "r_name"]
    assert data["result"]["row_count"] == 3
    assert data["result"]["truncated"] is True
    assert data["cost"]["db_queries"] == 1


def test_explain_endpoint(test_client: TestClient) -> None:
    resp = test_client.post(
        "/explain",
        json={"sql": "SELECT COUNT(*) FROM lineitem"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["estimated_rows_scanned"] > 500_000
    assert "lineitem" in data["tables_touched"]


def test_metrics_endpoints(test_client: TestClient) -> None:
    resp = test_client.get("/metrics/p2-test")
    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == "p2-test"
    assert data["total_probes"] >= 1
    assert data["total_db_queries"] >= 1
