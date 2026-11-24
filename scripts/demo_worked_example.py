"""Worked example end-to-end demo: 'find unusual delivery delays' (§7)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from agentq.api.app import create_app  # noqa: E402
from agentq.config import Settings  # noqa: E402


def main() -> None:
    db_path = Path(os.environ.get("AGENTQ_DB_PATH", "data/tpch_sf0_1.sqlite"))
    if not db_path.exists():
        raise FileNotFoundError(
            f"Database {db_path} not found. Run `make data-small` or `make data` first."
        )

    settings = Settings(db_path=db_path)
    app = create_app(settings=settings)

    print("=" * 92)
    print("AgentQ Worked Example Demo: 'find unusual delivery delays'")
    print(f"Database: {db_path}")
    print("=" * 92)
    print(
        f"{'Step':<8} {'Route':<14} {'Label':<20} {'ms':>8} "
        f"{'DB Qs':>6} {'Rows Scanned':>14}  Notes"
    )
    print("-" * 92)

    with TestClient(app) as client:
        def run_step(name: str, payload: dict) -> dict:
            resp = client.post("/probe", json=payload).json()
            cost = resp["cost"]
            note = resp.get("planner_note") or (
                resp["hints"][0]["message"] if resp.get("hints") else ""
            )
            print(
                f"{name:<8} {resp['route']:<14} {resp['label']:<20} "
                f"{cost['elapsed_ms']:>8.2f} {cost['db_queries']:>6} "
                f"{cost['actual_rows_scanned']:>14,}  {note[:55]}"
            )
            return resp

        # Step 1: Schema question
        run_step(
            "1",
            {
                "sql": "",
                "intent": "Which tables relate to deliveries and shipping?",
                "mode": "explore",
                "session_id": "demo",
            },
        )

        # Step 2: Average delay per nation (explore -> 5% sample + materialize join)
        base_sql = (
            "SELECT n.n_name, "
            "AVG(julianday(l.l_receiptdate) - julianday(l.l_commitdate)) AS avg_delay "
            "FROM lineitem l "
            "JOIN orders o ON l.l_orderkey = o.o_orderkey "
            "JOIN customer c ON o.o_custkey = c.c_custkey "
            "JOIN nation n ON c.c_nationkey = n.n_nationkey "
            "GROUP BY n.n_name ORDER BY avg_delay DESC"
        )
        run_step("2", {"sql": base_sql, "mode": "explore", "session_id": "demo"})

        # Step 3: Three variations with different filters -> partial-cache
        for idx, flt in enumerate(
            [
                "l.l_shipmode = 'AIR'",
                "l.l_returnflag = 'R'",
                "l.l_shipdate >= '1995-01-01'",
            ],
            start=1,
        ):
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
            run_step(f"3.{idx}", {"sql": var_sql, "mode": "explore", "session_id": "demo"})

        # Step 4: What-if delays over 2 days count as late (sandbox)
        run_step(
            "4",
            {
                "sql": (
                    "SELECT COUNT(*) AS late_shipments FROM agentq_lineitem_s05 "
                    "WHERE (julianday(l_receiptdate) - julianday(l_commitdate)) > 2"
                ),
                "mode": "what-if",
                "session_id": "demo",
                "what_if": {
                    "statements": [
                        "UPDATE agentq_lineitem_s05 "
                        "SET l_receiptdate = date(l_receiptdate, '+1 days')"
                    ]
                },
            },
        )

        # Step 5: Final check query (exact), then repeat (cache hit)
        final_sql = (
            "SELECT n.n_name, COUNT(*) AS late_cnt "
            "FROM lineitem l "
            "JOIN orders o ON l.l_orderkey = o.o_orderkey "
            "JOIN customer c ON o.o_custkey = c.c_custkey "
            "JOIN nation n ON c.c_nationkey = n.n_nationkey "
            "WHERE julianday(l.l_receiptdate) - julianday(l.l_commitdate) > 0 "
            "GROUP BY n.n_name ORDER BY late_cnt DESC LIMIT 5"
        )
        run_step("5a", {"sql": final_sql, "mode": "exact", "session_id": "demo"})
        run_step("5b", {"sql": final_sql, "mode": "exact", "session_id": "demo"})

        # Step 6: Misspelt column -> did_you_mean hint
        run_step(
            "6",
            {
                "sql": "SELECT COUNT(*) FROM lineitem WHERE l_recieptdate > '1995-01-01'",
                "mode": "exact",
                "session_id": "demo",
            },
        )

    print("=" * 92)


if __name__ == "__main__":
    main()
