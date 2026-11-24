"""Phase 1 unit tests: TPC-H loader row counts, SQLiteAdapter, and SchemaFactsStore."""

import sqlite3

import pytest

from agentq.cache.schema_facts import SchemaFactsStore
from agentq.engine.adapter import SQLiteAdapter

EXPECTED_SF01_COUNTS = {
    "region": 5,
    "nation": 25,
    "supplier": 1_000,
    "customer": 15_000,
    "part": 20_000,
    "partsupp": 80_000,
    "orders": 150_000,
    "lineitem": 600_572,
}


def test_tpch_sf01_row_counts(sqlite_adapter: SQLiteAdapter) -> None:
    tables = sqlite_adapter.list_tables(include_internal=False)
    assert set(tables) == set(EXPECTED_SF01_COUNTS.keys())
    for table, expected in EXPECTED_SF01_COUNTS.items():
        actual = sqlite_adapter.row_count(table)
        # lineitem count in TPC-H SF 0.1 is ~600k (600,572 in DuckDB dbgen)
        if table == "lineitem":
            assert 599_000 <= actual <= 602_000
        else:
            assert actual == expected


def test_sample_tables_exist_and_approx_5_percent(sqlite_adapter: SQLiteAdapter) -> None:
    all_tables = set(sqlite_adapter.list_tables(include_internal=True))
    for base in ("orders", "lineitem", "customer", "partsupp"):
        sample_name = f"agentq_{base}_s05"
        assert sample_name in all_tables
        base_cnt = sqlite_adapter.row_count(base)
        sample_cnt = sqlite_adapter.row_count(sample_name)
        ratio = sample_cnt / base_cnt
        assert 0.04 <= ratio <= 0.06, f"{sample_name} ratio={ratio:.4f}"


def test_adapter_read_only_blocks_writes(sqlite_adapter: SQLiteAdapter) -> None:
    with pytest.raises(sqlite3.OperationalError):
        sqlite_adapter.execute("DELETE FROM region WHERE r_regionkey = 0")


def test_schema_facts_build_and_search(sqlite_adapter: SQLiteAdapter) -> None:
    store = SchemaFactsStore()
    store.build_from_adapter(sqlite_adapter)

    assert len(store.table_names()) == 8
    lineitem = store.get_table("lineitem")
    assert lineitem is not None
    assert lineitem.sample_table == "agentq_lineitem_s05"
    assert "l_receiptdate" in lineitem.column_names()

    matches = store.search("Which tables relate to deliveries and shipping?")
    top_names = [m.name for m in matches[:3]]
    assert "lineitem" in top_names
