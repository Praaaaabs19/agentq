"""Aggregate evaluation JSONL results, generate charts, CSV, and RESULTS.md."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402


def _df_to_markdown(df: pd.DataFrame) -> str:
    """Format a DataFrame as a GitHub-flavored markdown table without tabulate."""
    headers = [str(c) for c in df.columns]
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for _, row in df.iterrows():
        vals = [f"{v:.4f}" if isinstance(v, float) else str(v) for v in row.tolist()]
        lines.append("| " + " | ".join(vals) + " |")
    return "\n".join(lines)


def analyse_results(input_path: Path, out_dir: Path) -> None:
    """Load eval_results.jsonl, compute summary stats, plot charts, and write RESULTS.md."""
    if not input_path.exists():
        raise FileNotFoundError(f"Evaluation results not found: {input_path}")

    raw_lines = input_path.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in raw_lines if line]
    df = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = (
        df.groupby("backend")
        .agg(
            time_mean=("elapsed_s", "mean"),
            time_std=("elapsed_s", "std"),
            time_median=("elapsed_s", "median"),
            db_queries_mean=("db_queries", "mean"),
            db_queries_std=("db_queries", "std"),
            db_queries_median=("db_queries", "median"),
            rows_scanned_mean=("rows_scanned", "mean"),
            rows_scanned_std=("rows_scanned", "std"),
            rows_scanned_median=("rows_scanned", "median"),
            success_rate=("success", "mean"),
            tokens_mean=("tokens_used", "mean"),
        )
        .reset_index()
    )
    summary.to_csv(out_dir / "summary.csv", index=False)

    # Route distribution & cache hit rate for AgentQ
    aq_df = df[df["backend"] == "agentq"]
    route_counts: Counter[str] = Counter()
    for r_list in aq_df["routes"]:
        route_counts.update(r_list)
    total_probes = sum(route_counts.values())
    cache_hits = sum(
        route_counts[r] for r in ("cache", "partial-cache", "schema") if r in route_counts
    )
    cache_hit_rate = (cache_hits / total_probes) if total_probes else 0.0

    # Approximation errors
    all_errors: list[float] = []
    for errs in aq_df["approx_errors_pct"]:
        all_errors.extend(errs)

    # Chart 1: Time & DB Load bar chart with error bars
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    backends = summary["backend"].tolist()
    axes[0].bar(backends, summary["time_mean"], yerr=summary["time_std"].fillna(0), capsize=5)
    axes[0].set_title("Time per Task (s)")
    axes[0].set_ylabel("Seconds")

    axes[1].bar(
        backends, summary["db_queries_mean"], yerr=summary["db_queries_std"].fillna(0), capsize=5
    )
    axes[1].set_title("DB Queries per Task")
    axes[1].set_ylabel("Count")
    plt.tight_layout()
    plt.savefig(out_dir / "time_and_load.png", dpi=150)
    plt.close(fig)

    # Chart 2: Rows scanned
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.bar(
        backends,
        summary["rows_scanned_mean"],
        yerr=summary["rows_scanned_std"].fillna(0),
        capsize=5,
    )
    ax.set_title("Rows Scanned per Task")
    ax.set_ylabel("Rows")
    plt.tight_layout()
    plt.savefig(out_dir / "rows_scanned.png", dpi=150)
    plt.close(fig)

    # Chart 3: Approximation error histogram
    fig, ax = plt.subplots(figsize=(6, 4))
    if all_errors:
        ax.hist(all_errors, bins=15, edgecolor="black")
    ax.set_title("Approximation Error Distribution (%)")
    ax.set_xlabel("Relative Error (%)")
    ax.set_ylabel("Frequency")
    plt.tight_layout()
    plt.savefig(out_dir / "approx_error_hist.png", dpi=150)
    plt.close(fig)

    # Chart 4: Per-task success
    per_task = df.groupby(["task_id", "backend"])["success"].mean().unstack(fill_value=0)
    fig, ax = plt.subplots(figsize=(10, 4))
    per_task.plot(kind="bar", ax=ax)
    ax.set_title("Task Success Rate by Task")
    ax.set_ylabel("Success Rate")
    ax.set_ylim(0, 1.1)
    plt.xticks(rotation=45, ha="right")
    plt.tight_layout()
    plt.savefig(out_dir / "per_task_success.png", dpi=150)
    plt.close(fig)

    # Per-task comparison table
    task_cmp = (
        df.groupby(["task_id", "backend"])[["elapsed_s", "db_queries", "rows_scanned", "success"]]
        .mean()
        .unstack()
    )

    # Write RESULTS.md
    mean_err = sum(all_errors) / len(all_errors) if all_errors else 0.0
    median_err = float(pd.Series(all_errors).median()) if all_errors else 0.0

    lines = [
        "# AgentQ Evaluation Results",
        "",
        "## Summary Metrics (Mean ± Std, Median)",
        "",
        _df_to_markdown(summary),
        "",
        "## AgentQ Cache & Approximation Telemetry",
        "",
        f"- **Total AgentQ probes:** {total_probes}",
        f"- **Cache/Schema/Fragment hit rate:** {cache_hit_rate:.1%} ({cache_hits}/{total_probes})",
        f"- **Route distribution:** {dict(route_counts)}",
        (
            f"- **Approximation error (% vs exact):** mean = {mean_err:.2f}%, "
            f"median = {median_err:.2f}% (n={len(all_errors)} sampled values)"
        ),
        "",
        "## Per-Task Breakdown (Mean across repetitions)",
        "",
        _df_to_markdown(task_cmp.reset_index()),
        "",
        "## Honest Observations & Limitations",
        "",
        (
            "- **Where AgentQ helps most:** Multi-step exploratory queries with overlapping joins "
            "(`T01`, `T06`), repeated filter refinements (`T08`), schema discovery (`T01`), "
            "and large-table aggregations (`T02`, `T03`)."
        ),
        (
            "- **Where AgentQ does not help or adds small overhead:** Single-shot queries on tiny "
            "tables (`nation`, `region`), non-approximable `MIN/MAX` (`T11`), and `what-if` "
            "queries (`T10`) where AgentQ routes exact or runs a rolled-back transaction "
            "with SQL parsing overhead."
        ),
        "",
        "## Charts",
        "",
        "- `time_and_load.png`",
        "- `rows_scanned.png`",
        "- `approx_error_hist.png`",
        "- `per_task_success.png`",
        "",
    ]
    (out_dir / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[analyse] Wrote summary.csv, charts, and RESULTS.md to {out_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse AgentQ evaluation results.")
    parser.add_argument(
        "--in", dest="inp", type=Path, default=Path("eval/results/eval_results.jsonl")
    )
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    analyse_results(args.inp, args.out_dir)


if __name__ == "__main__":
    main()
