"""Convert an existing SQLite TPC-H database into a native DuckDB file and verify row counts."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

import duckdb


def convert_sqlite_to_duckdb(sqlite_path: Path, out_path: Path) -> dict[str, tuple[int, int]]:
    """Copy every user table from `sqlite_path` to `out_path` and verify exact row counts."""
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    t0 = time.perf_counter()
    sconn = sqlite3.connect(f"file:{sqlite_path.resolve()}?mode=ro", uri=True)
    tables = [
        r[0]
        for r in sconn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    sqlite_counts = {
        tbl: int(sconn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
        for tbl in tables
    }
    sconn.close()

    ddb = duckdb.connect(str(out_path))
    ddb.execute("INSTALL sqlite; LOAD sqlite;")
    safe_sqlite = str(sqlite_path.resolve()).replace("'", "''")
    ddb.execute(f"ATTACH '{safe_sqlite}' AS src (TYPE sqlite, READ_ONLY)")

    results: dict[str, tuple[int, int]] = {}
    for tbl in tables:
        safe_tbl = tbl.replace('"', '""')
        ddb.execute(f'CREATE TABLE main."{safe_tbl}" AS SELECT * FROM src."{safe_tbl}"')
        duck_cnt = int(ddb.execute(f'SELECT COUNT(*) FROM main."{safe_tbl}"').fetchone()[0])  # type: ignore[index]
        sq_cnt = sqlite_counts[tbl]
        results[tbl] = (sq_cnt, duck_cnt)
        print(f"  {tbl:<24} sqlite={sq_cnt:>12,}  duckdb={duck_cnt:>12,}")
        if sq_cnt != duck_cnt:
            ddb.close()
            raise RuntimeError(
                f"Row count mismatch for table '{tbl}': sqlite={sq_cnt}, duckdb={duck_cnt}"
            )

    ddb.execute("DETACH src")
    ddb.close()
    print(f"[sqlite_to_duckdb] Done in {time.perf_counter() - t0:.2f}s -> {out_path}")
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert SQLite DB to native DuckDB file.")
    parser.add_argument("--sqlite", type=Path, required=True, help="Input SQLite database path")
    parser.add_argument("--out", type=Path, required=True, help="Output DuckDB database path")
    args = parser.parse_args()
    try:
        convert_sqlite_to_duckdb(args.sqlite, args.out)
    except Exception as exc:
        print(f"[sqlite_to_duckdb] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
