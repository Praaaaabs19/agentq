"""Phase 12: Exact-vs-sample accuracy, 95% CI coverage, <30-row warnings, and 4-way ablation."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.backends import AgentQBackend  # noqa: E402
from agentq.api.app import create_app  # noqa: E402
from agentq.config import Settings  # noqa: E402
from agentq.engine.adapter import SQLiteAdapter  # noqa: E402


def run_accuracy_check(
    db_path: Path, tasks_path: Path, out_dir: Path
) -> dict[str, Any]:
    """For every sample-routed probe in tasks.yaml, run exact counterpart and check CI coverage."""
    with tasks_path.open("r", encoding="utf-8") as fh:
        tasks = yaml.safe_load(fh)["tasks"]

    adapter = SQLiteAdapter(db_path, read_only=True)
    settings = Settings(db_path=db_path, log_path=out_dir / "probes_acc.jsonl")
    app = create_app(settings=settings)

    records: list[dict[str, Any]] = []
    total_groups = 0
    low_conf_groups = 0

    with TestClient(app) as client:
        for t in tasks:
            client.post("/cache/invalidate", json={})
            for step in t.get("replay_trace", []):
                sql = step.get("sql", "")
                mode = step.get("mode", "explore")
                if not sql.strip() or mode != "explore":
                    continue
                resp = client.post(
                    "/probe",
                    json={"sql": sql, "mode": "explore", "session_id": f"acc-{t['id']}"},
                ).json()
                if resp.get("route") != "sample":
                    continue

                approx = resp.get("approximation") or {}
                ci_95 = approx.get("ci_95") or {}
                low_conf = approx.get("low_confidence_groups") or []
                approx_cols = resp["result"]["columns"]
                approx_rows = resp["result"]["rows"]

                total_groups += len(approx_rows)
                low_conf_groups += len(low_conf)

                exact_res = adapter.execute(sql, max_rows=1000, timeout_s=60.0)
                exact_map = {str(r[0]): r for r in exact_res.rows if r}

                for r_idx, r_a in enumerate(approx_rows):
                    if not r_a:
                        continue
                    key = str(r_a[0])
                    r_e = exact_map.get(key)
                    if r_e is None:
                        continue
                    for c_idx, col_name in enumerate(approx_cols[1:], start=1):
                        va = r_a[c_idx]
                        ve = r_e[c_idx]
                        if not (isinstance(va, (int, float)) and isinstance(ve, (int, float))):
                            continue
                        rel_err = abs(float(va) - float(ve)) / max(abs(float(ve)), 1e-9) * 100.0
                        in_ci: bool | None = None
                        if col_name in ci_95 and r_idx < len(ci_95[col_name]):
                            bounds = ci_95[col_name][r_idx]
                            in_ci = float(bounds["low"]) <= float(ve) <= float(bounds["high"])
                        records.append(
                            {
                                "task_id": t["id"],
                                "group": key,
                                "metric": col_name,
                                "approx_val": float(va),
                                "exact_val": float(ve),
                                "rel_error_pct": round(rel_err, 4),
                                "in_ci_95": in_ci,
                                "is_low_conf_group": key in low_conf,
                            }
                        )

    out_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(records)
    df.to_csv(out_dir / "accuracy_ci.csv", index=False)

    ci_valid = df["in_ci_95"].dropna()
    ci_coverage = float(ci_valid.mean()) if len(ci_valid) > 0 else 0.0
    summary = {
        "n_comparisons": int(len(df)),
        "mean_rel_error_pct": round(float(df["rel_error_pct"].mean()), 3) if len(df) else 0.0,
        "median_rel_error_pct": round(float(df["rel_error_pct"].median()), 3) if len(df) else 0.0,
        "p95_rel_error_pct": (
            round(float(df["rel_error_pct"].quantile(0.95)), 3) if len(df) else 0.0
        ),
        "ci_95_coverage": round(ci_coverage, 4),
        "total_groups": total_groups,
        "low_conf_groups_flagged": low_conf_groups,
        "low_conf_group_rate": round(low_conf_groups / max(1, total_groups), 4),
    }
    (out_dir / "accuracy_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"[accuracy] {summary}")
    return summary


def run_ablation(
    db_path: Path, tasks_path: Path, out_dir: Path, reps: int = 3
) -> pd.DataFrame:
    """Run 4-way ablation: Full AgentQ vs Cache Off, Approx Off, Fragments Off, Hints Off."""
    with tasks_path.open("r", encoding="utf-8") as fh:
        tasks = yaml.safe_load(fh)["tasks"]

    configs: list[tuple[str, dict[str, Any]]] = [
        ("full_agentq", {}),
        ("no_cache", {"enable_cache": False}),
        ("no_approx", {"enable_approx": False}),
        ("no_fragments", {"enable_fragments": False}),
        ("no_hints", {"enable_hints": False}),
    ]

    rows: list[dict[str, Any]] = []
    for variant, flags in configs:
        settings = Settings(db_path=db_path, log_path=out_dir / "probes_ablation.jsonl", **flags)
        app = create_app(settings=settings)
        with TestClient(app) as client:
            backend = AgentQBackend(client=client)
            for rep in range(1, reps + 1):
                for t in tasks:
                    client.post("/cache/invalidate", json={})
                    t0 = time.perf_counter()
                    db_queries = 0
                    rows_scanned = 0
                    hints_count = 0
                    for step in t.get("replay_trace", []):
                        out = backend.run_sql(
                            step.get("sql", ""),
                            mode=step.get("mode", "explore"),
                            intent=step.get("intent", ""),
                            what_if_statements=step.get("what_if_statements"),
                            session_id=f"abl-{variant}-{t['id']}",
                        )
                        cost = out.get("cost", {})
                        db_queries += int(cost.get("db_queries", 0))
                        rows_scanned += int(cost.get("actual_rows_scanned", 0))
                        hints_count += len(out.get("hints") or [])
                    rows.append(
                        {
                            "variant": variant,
                            "rep": rep,
                            "task_id": t["id"],
                            "elapsed_s": round(time.perf_counter() - t0, 4),
                            "db_queries": db_queries,
                            "rows_scanned": rows_scanned,
                            "hints_returned": hints_count,
                        }
                    )

    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "ablation_raw.csv", index=False)
    summary = (
        df.groupby("variant")
        .agg(
            time_mean=("elapsed_s", "mean"),
            db_queries_mean=("db_queries", "mean"),
            rows_scanned_mean=("rows_scanned", "mean"),
            hints_mean=("hints_returned", "mean"),
        )
        .reset_index()
    )
    summary.to_csv(out_dir / "ablation.csv", index=False)
    print(f"[ablation] Saved to {out_dir / 'ablation.csv'}")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase 12 accuracy check and ablation.")
    parser.add_argument("--db", type=Path, default=Path("data/tpch_sf0_1.sqlite"))
    parser.add_argument("--tasks", type=Path, default=Path("agent/tasks.yaml"))
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    run_accuracy_check(args.db, args.tasks, args.out_dir)
    run_ablation(args.db, args.tasks, args.out_dir, reps=args.reps)


if __name__ == "__main__":
    main()
