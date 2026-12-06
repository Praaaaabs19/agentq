"""Evaluation harness: baseline (DirectBackend) vs AgentQBackend race (LLM or replay)."""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
import yaml
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.backends import AgentQBackend, DirectBackend, QueryBackend  # noqa: E402
from agent.llm_agent import run_llm_task  # noqa: E402
from agentq.api.app import create_app  # noqa: E402
from agentq.config import Settings  # noqa: E402
from agentq.engine.adapter import QueryTimeoutError, SQLiteAdapter  # noqa: E402


def _git_commit_hash() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        )
        return out.strip()
    except Exception:
        return "unknown"


def _machine_specs() -> dict[str, Any]:
    mem_gb: float | None = None
    try:
        if sys.platform == "darwin":
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True)
            mem_gb = round(int(out.strip()) / (1024**3), 2)
    except Exception:
        mem_gb = None
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "memory_gb": mem_gb,
    }


def _rows_match(
    actual: list[list[Any]], expected: list[list[Any]], comparison: str
) -> bool:
    if len(actual) != len(expected):
        return False
    tol = 0.0
    if comparison.startswith("numeric_tol:"):
        tol = float(comparison.split(":", 1)[1])

    for r_act, r_exp in zip(actual, expected, strict=True):
        if len(r_act) != len(r_exp):
            return False
        for v_a, v_e in zip(r_act, r_exp, strict=True):
            if isinstance(v_e, (int, float)) and isinstance(v_a, (int, float)):
                denom = abs(v_e) if abs(v_e) > 1e-9 else 1.0
                if abs(float(v_a) - float(v_e)) / denom > max(tol, 1e-6):
                    return False
            elif str(v_a) != str(v_e):
                return False
    return True


def _compute_approx_errors(
    approx_probes: list[tuple[str, list[list[Any]]]],
    adapter: SQLiteAdapter,
) -> list[float]:
    """Compute % error of each sampled probe against its offline exact counterpart."""
    errors: list[float] = []
    for sql, approx_rows in approx_probes:
        if not sql.strip() or not approx_rows:
            continue
        try:
            exact_res = adapter.execute(sql, max_rows=1000, timeout_s=60.0)
        except Exception:
            continue
        exact_map = {str(r[0]): r for r in exact_res.rows if r}
        for r_a in approx_rows:
            if not r_a:
                continue
            key = str(r_a[0])
            r_e = exact_map.get(key)
            if r_e is None:
                continue
            for va, ve in zip(r_a[1:], r_e[1:], strict=False):
                if isinstance(va, (int, float)) and isinstance(ve, (int, float)) and abs(ve) > 1e-9:
                    errors.append(abs(float(va) - float(ve)) / abs(float(ve)) * 100.0)
    return errors


def _run_replay_task(
    task: dict[str, Any],
    backend: QueryBackend,
    gt_rows: list[list[Any]] | None,
    adapter: SQLiteAdapter,
    *,
    sf: float,
    seed: int,
    commit: str,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    db_queries = 0
    rows_scanned = 0
    routes: list[str] = []
    approx_probes: list[tuple[str, list[list[Any]]]] = []
    last_rows: list[list[Any]] = []
    trace = task.get("replay_trace", [])
    timed_out = False

    for step in trace:
        sql = step.get("sql", "")
        mode = step.get("mode", "explore")
        intent = step.get("intent", "")
        what_if = step.get("what_if_statements")
        out = backend.run_sql(
            sql,
            mode=mode,
            intent=intent,
            what_if_statements=what_if,
            session_id=f"replay-{backend.name}-{task['id']}",
        )
        cost = out.get("cost", {})
        db_queries += int(cost.get("db_queries", 0))
        rows_scanned += int(cost.get("actual_rows_scanned", 0))
        route = str(out.get("route", "unknown"))
        routes.append(route)
        hints = out.get("hints") or []
        if out.get("status") == "timeout" or any(h.get("kind") == "timeout" for h in hints):
            timed_out = True
            break
        if out.get("status") == "ok":
            last_rows = out.get("result", {}).get("rows", [])
            if out.get("label") in ("approximate", "cached-approximate") and sql.strip():
                approx_probes.append((sql, last_rows))

    elapsed_s = timeout_s if timed_out else (time.perf_counter() - t0)
    status = "timeout" if timed_out else "ok"
    success = (
        False
        if (timed_out or gt_rows is None)
        else _rows_match(last_rows, gt_rows, task.get("comparison", "exact"))
    )
    approx_errors = (
        _compute_approx_errors(approx_probes, adapter)
        if (backend.name == "agentq" and not timed_out)
        else []
    )
    cache_hits = sum(1 for r in routes if r in ("cache", "partial-cache", "schema"))
    cache_hit_rate = (cache_hits / len(routes)) if routes else 0.0
    return {
        "sf": sf,
        "seed": seed,
        "commit": commit,
        "task_id": task["id"],
        "backend": backend.name,
        "status": status,
        "elapsed_s": round(elapsed_s, 4),
        "db_queries": db_queries,
        "rows_scanned": rows_scanned,
        "steps": len(trace),
        "tokens_used": 0,
        "cache_hit_rate": round(cache_hit_rate, 4),
        "success": success,
        "routes": routes,
        "approx_errors_pct": approx_errors,
    }


def run_evaluation(
    *,
    db_path: Path,
    tasks_path: Path,
    out_path: Path,
    mode: str = "replay",
    reps: int = 5,
    sf: float = 0.1,
    seed: int = 42,
    csv_out: Path | None = None,
    timeout_s: float = 30.0,
    gt_file: Path | None = None,
) -> list[dict[str, Any]]:
    """Run all tasks `reps` times on DirectBackend and AgentQBackend, saving JSONL and CSV."""
    random.seed(seed)
    commit = _git_commit_hash()
    specs = _machine_specs()

    with tasks_path.open("r", encoding="utf-8") as fh:
        tasks = yaml.safe_load(fh)["tasks"]

    adapter = SQLiteAdapter(db_path, read_only=True)
    gt_cache: dict[str, list[list[Any]] | None] = {}
    if gt_file is not None:
        gt_payload = json.loads(gt_file.read_text(encoding="utf-8"))
        gt_tasks = gt_payload.get("tasks", {})
        for t in tasks:
            entry = gt_tasks.get(t["id"])
            gt_cache[t["id"]] = entry["rows"] if entry is not None else None
        print(f"[gt] Loaded ground truth from {gt_file} ({len(gt_cache)} tasks)", flush=True)
    else:
        for t in tasks:
            print(f"[gt] Computing ground truth for {t['id']}...", flush=True)
            try:
                gt_cache[t["id"]] = adapter.execute(
                    t["ground_truth_sql"], max_rows=1000, timeout_s=timeout_s
                ).rows
            except QueryTimeoutError:
                print(f"[gt] {t['id']} timed out at {timeout_s}s", flush=True)
                gt_cache[t["id"]] = None

    direct_backend = DirectBackend(db_path, timeout_s=timeout_s)
    settings = Settings(
        db_path=db_path,
        default_timeout_s=timeout_s,
        log_path=out_path.parent / "probes_eval.jsonl",
    )
    app = create_app(settings=settings)

    records: list[dict[str, Any]] = []
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    with TestClient(app) as client:
        agentq_backend = AgentQBackend(client=client, timeout_s=timeout_s)

        for rep in range(1, reps + 1):
            for backend in (direct_backend, agentq_backend):
                for t in tasks:
                    if backend.name == "agentq":
                        client.post("/cache/invalidate", json={})

                    if mode == "llm":
                        res = run_llm_task(
                            task_id=t["id"],
                            question=t["question"],
                            backend=backend,
                        )
                        cache_hits = sum(
                            1 for r in res.routes if r in ("cache", "partial-cache", "schema")
                        )
                        probe_log_path = out_path.parent / "llm_probes.jsonl"
                        with probe_log_path.open("a", encoding="utf-8") as plf:
                            for pl in res.probe_logs:
                                plf.write(json.dumps({**pl, "rep": rep}) + "\n")
                        rec = {
                            "sf": sf,
                            "seed": seed,
                            "commit": commit,
                            "rep": rep,
                            "task_id": t["id"],
                            "backend": backend.name,
                            "elapsed_s": res.elapsed_s,
                            "db_queries": res.db_queries,
                            "rows_scanned": res.rows_scanned,
                            "steps": res.steps,
                            "tokens_used": res.tokens_used,
                            "hints_received": res.hints_received,
                            "hints_acted_on": res.hints_acted_on,
                            "cache_hit_rate": round(
                                (cache_hits / len(res.routes)) if res.routes else 0.0, 4
                            ),
                            "success": (
                                False
                                if gt_cache[t["id"]] is None
                                else _rows_match(
                                    res.final_rows,
                                    gt_cache[t["id"]] or [],
                                    t.get("comparison", "exact"),
                                )
                            ),
                            "status": "ok",
                            "routes": res.routes,
                            "approx_errors_pct": [],
                        }
                    else:
                        rec = _run_replay_task(
                            t,
                            backend,
                            gt_cache[t["id"]],
                            adapter,
                            sf=sf,
                            seed=seed,
                            commit=commit,
                            timeout_s=timeout_s,
                        )
                        rec["rep"] = rep

                    print(
                        f"[eval] sf={sf} rep={rep}/{reps} backend={backend.name} "
                        f"task={t['id']} status={rec.get('status', 'ok')} "
                        f"time={rec['elapsed_s']}s success={rec['success']}",
                        flush=True,
                    )
                    records.append(rec)
                    with out_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec) + "\n")

    # Save raw CSV + metadata
    df = pd.DataFrame(records)
    csv_target = csv_out or out_path.with_suffix(".csv")
    df_csv = df.copy()
    df_csv["routes"] = df_csv["routes"].apply(json.dumps)
    df_csv["approx_errors_pct"] = df_csv["approx_errors_pct"].apply(json.dumps)
    df_csv.to_csv(csv_target, index=False)

    meta_path = out_path.parent / f"meta_sf{str(sf).replace('.', '_')}.json"
    meta_path.write_text(
        json.dumps(
            {
                "sf": sf,
                "seed": seed,
                "reps": reps,
                "mode": mode,
                "commit": commit,
                "db_path": str(db_path),
                "machine": specs,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"[run_eval] Completed {len(records)} runs (sf={sf}, mode={mode}) -> {csv_target}")
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Run AgentQ vs Direct evaluation.")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.environ.get("AGENTQ_DB_PATH", "data/tpch_sf0_1.sqlite")),
    )
    parser.add_argument("--sf", type=float, default=0.1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--tasks", type=Path, default=Path("agent/tasks.yaml"))
    parser.add_argument("--out", type=Path, default=Path("eval/results/eval_results.jsonl"))
    parser.add_argument("--csv-out", type=Path, default=None)
    parser.add_argument("--mode", choices=["replay", "llm"], default="replay")
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--timeout-s", type=float, default=30.0)
    parser.add_argument("--gt-file", type=Path, default=None)
    args = parser.parse_args()
    run_evaluation(
        db_path=args.db,
        tasks_path=args.tasks,
        out_path=args.out,
        mode=args.mode,
        reps=args.reps,
        sf=args.sf,
        seed=args.seed,
        csv_out=args.csv_out,
        timeout_s=args.timeout_s,
        gt_file=args.gt_file,
    )


if __name__ == "__main__":
    main()
