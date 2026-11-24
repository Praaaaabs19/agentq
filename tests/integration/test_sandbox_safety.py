"""Phase 6 integration & safety tests: what-if queries never mutate the real database."""

import hashlib

from fastapi.testclient import TestClient

from agentq.engine.adapter import SQLiteAdapter


def _db_table_checksums(adapter: SQLiteAdapter) -> dict[str, tuple[int, str]]:
    """Compute row count and content checksum for every user table."""
    checksums: dict[str, tuple[int, str]] = {}
    for tbl in adapter.list_tables(include_internal=False):
        cnt = adapter.row_count(tbl)
        # Sample deterministic checksum over all rows for small tables, or count + sum of PKs
        if cnt <= 25_000:
            res = adapter.execute(f"SELECT * FROM {tbl}", max_rows=25_000)
            h = hashlib.sha256(repr(res.rows).encode("utf-8")).hexdigest()[:16]
        else:
            res = adapter.execute(f"SELECT COUNT(*), MIN(rowid), MAX(rowid) FROM {tbl}", max_rows=1)
            h = hashlib.sha256(repr(res.rows).encode("utf-8")).hexdigest()[:16]
        checksums[tbl] = (cnt, h)
    return checksums


def test_what_if_worked_example_and_db_unchanged(
    test_client: TestClient, sqlite_adapter: SQLiteAdapter
) -> None:
    before = _db_table_checksums(sqlite_adapter)

    # Burst of destructive what-if probes
    r1 = test_client.post(
        "/probe",
        json={
            "sql": (
                "SELECT COUNT(*) AS late_cnt FROM agentq_lineitem_s05 "
                "WHERE (julianday(l_receiptdate) - julianday(l_commitdate)) > 2"
            ),
            "mode": "what-if",
            "session_id": "p6-safe",
            "what_if": {
                "statements": [
                    "UPDATE agentq_lineitem_s05 SET l_receiptdate = date(l_receiptdate, '+3 days')"
                ]
            },
        },
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["status"] == "ok"
    assert d1["label"] == "sandbox"
    assert d1["route"] == "sandbox"

    # Delete all rows from nation in sandbox -> query returns 0, real DB untouched!
    r2 = test_client.post(
        "/probe",
        json={
            "sql": "SELECT COUNT(*) FROM nation",
            "mode": "what-if",
            "session_id": "p6-safe",
            "what_if": {"statements": ["DELETE FROM nation"]},
        },
    )
    assert r2.status_code == 200
    assert r2.json()["result"]["rows"] == [[0]]
    assert r2.json()["label"] == "sandbox"

    # DDL attempt must be blocked with error response
    r_bad = test_client.post(
        "/probe",
        json={
            "sql": "SELECT COUNT(*) FROM nation",
            "mode": "what-if",
            "session_id": "p6-safe",
            "what_if": {"statements": ["DROP TABLE nation"]},
        },
    )
    assert r_bad.status_code == 200
    assert r_bad.json()["status"] == "error"
    assert r_bad.json()["hints"][0]["kind"] == "sandbox_validation"

    after = _db_table_checksums(sqlite_adapter)
    assert before == after
