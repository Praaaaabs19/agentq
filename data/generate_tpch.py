"""Generate TPC-H dataset using DuckDB and load into SQLite with indexes and sample tables."""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

import duckdb

TPCH_TABLES = [
    "region",
    "nation",
    "supplier",
    "customer",
    "part",
    "partsupp",
    "orders",
    "lineitem",
]

DDL_STATEMENTS = [
    """
    CREATE TABLE region (
        r_regionkey INTEGER PRIMARY KEY,
        r_name TEXT NOT NULL,
        r_comment TEXT
    )
    """,
    """
    CREATE TABLE nation (
        n_nationkey INTEGER PRIMARY KEY,
        n_name TEXT NOT NULL,
        n_regionkey INTEGER NOT NULL,
        n_comment TEXT,
        FOREIGN KEY (n_regionkey) REFERENCES region(r_regionkey)
    )
    """,
    """
    CREATE TABLE supplier (
        s_suppkey INTEGER PRIMARY KEY,
        s_name TEXT NOT NULL,
        s_address TEXT NOT NULL,
        s_nationkey INTEGER NOT NULL,
        s_phone TEXT NOT NULL,
        s_acctbal REAL NOT NULL,
        s_comment TEXT,
        FOREIGN KEY (s_nationkey) REFERENCES nation(n_nationkey)
    )
    """,
    """
    CREATE TABLE customer (
        c_custkey INTEGER PRIMARY KEY,
        c_name TEXT NOT NULL,
        c_address TEXT NOT NULL,
        c_nationkey INTEGER NOT NULL,
        c_phone TEXT NOT NULL,
        c_acctbal REAL NOT NULL,
        c_mktsegment TEXT NOT NULL,
        c_comment TEXT,
        FOREIGN KEY (c_nationkey) REFERENCES nation(n_nationkey)
    )
    """,
    """
    CREATE TABLE part (
        p_partkey INTEGER PRIMARY KEY,
        p_name TEXT NOT NULL,
        p_mfgr TEXT NOT NULL,
        p_brand TEXT NOT NULL,
        p_type TEXT NOT NULL,
        p_size INTEGER NOT NULL,
        p_container TEXT NOT NULL,
        p_retailprice REAL NOT NULL,
        p_comment TEXT
    )
    """,
    """
    CREATE TABLE partsupp (
        ps_partkey INTEGER NOT NULL,
        ps_suppkey INTEGER NOT NULL,
        ps_availqty INTEGER NOT NULL,
        ps_supplycost REAL NOT NULL,
        ps_comment TEXT,
        PRIMARY KEY (ps_partkey, ps_suppkey),
        FOREIGN KEY (ps_partkey) REFERENCES part(p_partkey),
        FOREIGN KEY (ps_suppkey) REFERENCES supplier(s_suppkey)
    )
    """,
    """
    CREATE TABLE orders (
        o_orderkey INTEGER PRIMARY KEY,
        o_custkey INTEGER NOT NULL,
        o_orderstatus TEXT NOT NULL,
        o_totalprice REAL NOT NULL,
        o_orderdate TEXT NOT NULL,
        o_orderpriority TEXT NOT NULL,
        o_clerk TEXT NOT NULL,
        o_shippriority INTEGER NOT NULL,
        o_comment TEXT,
        FOREIGN KEY (o_custkey) REFERENCES customer(c_custkey)
    )
    """,
    """
    CREATE TABLE lineitem (
        l_orderkey INTEGER NOT NULL,
        l_partkey INTEGER NOT NULL,
        l_suppkey INTEGER NOT NULL,
        l_linenumber INTEGER NOT NULL,
        l_quantity REAL NOT NULL,
        l_extendedprice REAL NOT NULL,
        l_discount REAL NOT NULL,
        l_tax REAL NOT NULL,
        l_returnflag TEXT NOT NULL,
        l_linestatus TEXT NOT NULL,
        l_shipdate TEXT NOT NULL,
        l_commitdate TEXT NOT NULL,
        l_receiptdate TEXT NOT NULL,
        l_shipinstruct TEXT NOT NULL,
        l_shipmode TEXT NOT NULL,
        l_comment TEXT,
        PRIMARY KEY (l_orderkey, l_linenumber),
        FOREIGN KEY (l_orderkey) REFERENCES orders(o_orderkey),
        FOREIGN KEY (l_partkey) REFERENCES part(p_partkey),
        FOREIGN KEY (l_suppkey) REFERENCES supplier(s_suppkey)
    )
    """,
]

INDEX_STATEMENTS = [
    "CREATE INDEX idx_nation_region ON nation(n_regionkey)",
    "CREATE INDEX idx_supplier_nation ON supplier(s_nationkey)",
    "CREATE INDEX idx_customer_nation ON customer(c_nationkey)",
    "CREATE INDEX idx_partsupp_suppkey ON partsupp(ps_suppkey)",
    "CREATE INDEX idx_orders_custkey ON orders(o_custkey)",
    "CREATE INDEX idx_orders_orderdate ON orders(o_orderdate)",
    "CREATE INDEX idx_lineitem_orderkey ON lineitem(l_orderkey)",
    "CREATE INDEX idx_lineitem_partkey ON lineitem(l_partkey)",
    "CREATE INDEX idx_lineitem_suppkey ON lineitem(l_suppkey)",
    "CREATE INDEX idx_lineitem_shipdate ON lineitem(l_shipdate)",
    "CREATE INDEX idx_lineitem_commitdate ON lineitem(l_commitdate)",
    "CREATE INDEX idx_lineitem_receiptdate ON lineitem(l_receiptdate)",
]

SAMPLE_STATEMENTS = [
    # Correlated 5% sample on orderkey so lineitem JOIN orders stays consistent
    """
    CREATE TABLE agentq_orders_s05 AS
    SELECT * FROM orders
    WHERE (((o_orderkey * 1103515245 + 12345) & 2147483647) % 100) < 5
    """,
    """
    CREATE TABLE agentq_lineitem_s05 AS
    SELECT * FROM lineitem
    WHERE (((l_orderkey * 1103515245 + 12345) & 2147483647) % 100) < 5
    """,
    """
    CREATE TABLE agentq_customer_s05 AS
    SELECT * FROM customer
    WHERE (((c_custkey * 1103515245 + 12345) & 2147483647) % 100) < 5
    """,
    """
    CREATE TABLE agentq_partsupp_s05 AS
    SELECT * FROM partsupp
    WHERE ((((ps_partkey * 1009 + ps_suppkey) * 1103515245 + 12345) & 2147483647) % 100) < 5
    """,
    "CREATE INDEX idx_s05_orders_orderkey ON agentq_orders_s05(o_orderkey)",
    "CREATE INDEX idx_s05_orders_custkey ON agentq_orders_s05(o_custkey)",
    "CREATE INDEX idx_s05_lineitem_orderkey ON agentq_lineitem_s05(l_orderkey)",
    "CREATE INDEX idx_s05_lineitem_partkey ON agentq_lineitem_s05(l_partkey)",
    "CREATE INDEX idx_s05_lineitem_suppkey ON agentq_lineitem_s05(l_suppkey)",
]


def _normalize_row(row: tuple) -> tuple:
    """Convert DuckDB date/Decimal values into SQLite-friendly primitives."""
    out = []
    for val in row:
        if hasattr(val, "isoformat"):
            out.append(val.isoformat())
        elif type(val).__name__ == "Decimal":
            out.append(float(val))
        else:
            out.append(val)
    return tuple(out)


def generate_tpch(sf: float, out_path: Path, batch_size: int = 50_000) -> dict[str, int]:
    """Generate TPC-H at scale factor `sf` and load into SQLite at `out_path`."""
    t0 = time.perf_counter()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    print(f"[generate_tpch] Generating TPC-H sf={sf} in DuckDB...")
    ddb = duckdb.connect(":memory:")
    ddb.execute("INSTALL tpch; LOAD tpch;")
    ddb.execute(f"CALL dbgen(sf={sf});")

    print(f"[generate_tpch] Loading into SQLite: {out_path}")
    sconn = sqlite3.connect(str(out_path))
    sconn.execute("PRAGMA journal_mode = OFF")
    sconn.execute("PRAGMA synchronous = OFF")
    sconn.execute("PRAGMA temp_store = MEMORY")
    sconn.execute("PRAGMA cache_size = -65536")

    for ddl in DDL_STATEMENTS:
        sconn.execute(ddl)
    sconn.commit()

    counts: dict[str, int] = {}
    for table in TPCH_TABLES:
        cur = ddb.execute(f"SELECT * FROM {table}")
        ncols = len(cur.description)
        placeholders = ", ".join(["?"] * ncols)
        insert_sql = f"INSERT INTO {table} VALUES ({placeholders})"

        total = 0
        sconn.execute("BEGIN")
        while True:
            batch = cur.fetchmany(batch_size)
            if not batch:
                break
            sconn.executemany(insert_sql, [_normalize_row(r) for r in batch])
            total += len(batch)
        sconn.commit()
        counts[table] = total
        print(f"  loaded {table}: {total:,} rows")

    ddb.close()

    print("[generate_tpch] Creating indexes...")
    for idx_sql in INDEX_STATEMENTS:
        sconn.execute(idx_sql)
    sconn.commit()

    print("[generate_tpch] Creating 5% sample tables (agentq_*_s05)...")
    for sample_sql in SAMPLE_STATEMENTS:
        sconn.execute(sample_sql)
    sconn.commit()

    print("[generate_tpch] Running ANALYZE...")
    sconn.execute("ANALYZE")
    sconn.commit()

    sconn.execute("PRAGMA journal_mode = WAL")
    sconn.execute("PRAGMA synchronous = NORMAL")
    sconn.close()

    elapsed = time.perf_counter() - t0
    print(f"[generate_tpch] Done in {elapsed:.2f}s")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate TPC-H SQLite database via DuckDB.")
    parser.add_argument("--sf", type=float, default=0.1, help="TPC-H scale factor (default: 0.1)")
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("data/tpch_sf0_1.sqlite"),
        help="Output SQLite path",
    )
    args = parser.parse_args()
    generate_tpch(sf=args.sf, out_path=args.out)


if __name__ == "__main__":
    main()
