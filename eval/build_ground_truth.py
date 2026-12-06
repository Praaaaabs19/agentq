"""Build ground-truth JSON files using DuckDB (with optional SQL overrides)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import yaml


def _normalize_cell(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return val


def format_sf_tag(sf: float) -> str:
    """Format scale factor cleanly for filenames: 0.1 -> '0_1', 1.0 -> '1', 5.0 -> '5'."""
    if float(sf).is_integer():
        return str(int(sf))
    return str(sf).replace(".", "_")


def build_ground_truth(
    *,
    sf: float,
    duckdb_path: Path,
    tasks_path: Path = Path("agent/tasks.yaml"),
    overrides_path: Path = Path("eval/duckdb_overrides.yaml"),
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Execute each task's reference query in DuckDB and save results to JSON."""
    if not duckdb_path.exists():
        raise FileNotFoundError(f"DuckDB file not found: {duckdb_path}")

    with tasks_path.open("r", encoding="utf-8") as fh:
        tasks = yaml.safe_load(fh)["tasks"]

    overrides: dict[str, str] = {}
    if overrides_path.exists():
        with overrides_path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
            overrides = data.get("overrides") or {}

    ddb = duckdb.connect(str(duckdb_path), read_only=True)
    task_results: dict[str, Any] = {}

    for t in tasks:
        tid = t["id"]
        used_override = tid in overrides
        sql = overrides[tid] if used_override else t["ground_truth_sql"]
        t0 = time.perf_counter()
        cur = ddb.execute(sql)
        rows = [[_normalize_cell(c) for c in row] for row in cur.fetchmany(1000)]
        elapsed_s = round(time.perf_counter() - t0, 4)
        task_results[tid] = {
            "rows": rows,
            "row_count": len(rows),
            "elapsed_s": elapsed_s,
            "engine": "duckdb",
            "used_override": used_override,
        }
        print(
            f"  [gt-duckdb] {tid:<34} rows={len(rows):>4}  time={elapsed_s:.4f}s"
            + (" (override)" if used_override else ""),
            flush=True,
        )

    ddb.close()

    target = out_path or Path(f"eval/ground_truth/gt_sf{format_sf_tag(sf)}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "sf": sf,
        "engine": "duckdb",
        "duckdb_path": str(duckdb_path),
        "tasks": task_results,
    }
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[build_ground_truth] Saved -> {target}")
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Build ground truth JSON via DuckDB.")
    parser.add_argument("--sf", type=float, required=True, help="Scale factor (e.g. 0.1, 1, 5)")
    parser.add_argument("--duckdb", type=Path, required=True, help="Input DuckDB database path")
    parser.add_argument("--tasks", type=Path, default=Path("agent/tasks.yaml"))
    parser.add_argument("--overrides", type=Path, default=Path("eval/duckdb_overrides.yaml"))
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    try:
        build_ground_truth(
            sf=args.sf,
            duckdb_path=args.duckdb,
            tasks_path=args.tasks,
            overrides_path=args.overrides,
            out_path=args.out,
        )
    except Exception as exc:
        print(f"[build_ground_truth] ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
