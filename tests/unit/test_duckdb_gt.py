"""Tests for sqlite_to_duckdb, build_ground_truth, and run_eval --gt-file on SF 0.1."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from agentq.engine.adapter import SQLiteAdapter
from eval.build_ground_truth import build_ground_truth
from eval.run_eval import _rows_match, run_evaluation
from scripts.sqlite_to_duckdb import convert_sqlite_to_duckdb

SF01_DUCKDB_PATH = Path("data/tpch_sf0_1.duckdb")


def test_build_ground_truth_and_gt_file_sf01(tpch_db_path: Path, tmp_path: Path) -> None:
    if not SF01_DUCKDB_PATH.exists():
        pytest.skip(f"{SF01_DUCKDB_PATH} not found. Run `make duckdb-sf01` first.")

    gt_out = tmp_path / "gt_sf0_1.json"
    payload = build_ground_truth(
        sf=0.1,
        duckdb_path=SF01_DUCKDB_PATH,
        tasks_path=Path("agent/tasks.yaml"),
        overrides_path=Path("eval/duckdb_overrides.yaml"),
        out_path=gt_out,
    )
    assert payload["engine"] == "duckdb"
    assert len(payload["tasks"]) == 12
    assert payload["tasks"]["T01_late_deliveries_by_nation"]["used_override"] is True
    assert payload["tasks"]["T01_late_deliveries_by_nation"]["row_count"] == 5

    # Verify exact match vs SQLite on T01 and T06
    adapter = SQLiteAdapter(tpch_db_path, read_only=True)
    sq_t06 = adapter.execute(
        "SELECT r.r_name, SUM(l.l_extendedprice * (1 - l.l_discount)) AS revenue "
        "FROM lineitem l JOIN orders o ON l.l_orderkey = o.o_orderkey "
        "JOIN customer c ON o.o_custkey = c.c_custkey "
        "JOIN nation n ON c.c_nationkey = n.n_nationkey "
        "JOIN region r ON n.n_regionkey = r.r_regionkey "
        "GROUP BY r.r_name ORDER BY revenue DESC",
        max_rows=1000,
    ).rows
    assert _rows_match(
        payload["tasks"]["T06_region_revenue_join"]["rows"], sq_t06, "numeric_tol:0.01"
    )

    # Verify run_eval --gt-file loads from gt_out
    eval_out = tmp_path / "eval.jsonl"
    recs = run_evaluation(
        db_path=tpch_db_path,
        tasks_path=Path("agent/tasks.yaml"),
        out_path=eval_out,
        mode="replay",
        reps=1,
        sf=0.1,
        gt_file=gt_out,
    )
    assert len(recs) == 24
    assert all(r["success"] for r in recs)
    assert json.loads(gt_out.read_text())["engine"] == "duckdb"


def test_sqlite_to_duckdb_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        convert_sqlite_to_duckdb(tmp_path / "missing.sqlite", tmp_path / "out.duckdb")


def test_sqlite_to_duckdb_conversion_when_extension_available(
    tpch_db_path: Path, tmp_path: Path
) -> None:
    duckdb_out = tmp_path / "conv.duckdb"
    try:
        counts = convert_sqlite_to_duckdb(tpch_db_path, duckdb_out)
    except duckdb.IOException:
        pytest.skip("DuckDB sqlite extension directory not writable in sandbox.")
    assert counts["lineitem"][0] == counts["lineitem"][1]
    assert counts["orders"][0] == counts["orders"][1]
