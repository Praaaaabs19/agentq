"""Phase 1 integration tests: /health and /schema endpoints."""

from fastapi.testclient import TestClient


def test_health_endpoint(test_client: TestClient) -> None:
    resp = test_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["db_backend"] == "sqlite"
    assert data["tables"] == 8


def test_schema_endpoints(test_client: TestClient) -> None:
    resp = test_client.get("/schema")
    assert resp.status_code == 200
    data = resp.json()
    assert data["table_count"] == 8
    assert "lineitem" in data["tables"]
    assert "orders" in data["tables"]

    resp_li = test_client.get("/schema/lineitem")
    assert resp_li.status_code == 200
    li = resp_li.json()
    assert li["name"] == "lineitem"
    assert li["sample_table"] == "agentq_lineitem_s05"
    col_names = [c["name"] for c in li["columns"]]
    assert "l_receiptdate" in col_names
    assert "l_commitdate" in col_names

    resp_404 = test_client.get("/schema/nonexistent_table")
    assert resp_404.status_code == 404
