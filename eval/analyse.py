"""Aggregate multi-scale evaluation CSVs, accuracy/ablation data, charts, and RESULTS.md."""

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


def _p95(s: pd.Series) -> float:
    return float(s.quantile(0.95))


def _load_scale_frames(results_dir: Path) -> pd.DataFrame:
    """Load all raw_sf*.csv files (or fallback to eval_results.jsonl)."""
    csvs = sorted(results_dir.glob("raw_sf*.csv"))
    frames: list[pd.DataFrame] = []
    for p in csvs:
        df = pd.read_csv(p)
        if "routes" in df.columns:
            df["routes"] = df["routes"].apply(
                lambda x: json.loads(x) if isinstance(x, str) else x
            )
        if "approx_errors_pct" in df.columns:
            df["approx_errors_pct"] = df["approx_errors_pct"].apply(
                lambda x: json.loads(x) if isinstance(x, str) else x
            )
        frames.append(df)
    if frames:
        return pd.concat(frames, ignore_index=True)

    fallback = results_dir / "eval_results.jsonl"
    if fallback.exists():
        rows = [
            json.loads(line)
            for line in fallback.read_text(encoding="utf-8").splitlines()
            if line
        ]
        df = pd.DataFrame(rows)
        if "sf" not in df.columns:
            df["sf"] = 0.1
        return df
    raise FileNotFoundError(f"No raw_sf*.csv or eval_results.jsonl found in {results_dir}")


def analyse_results(results_dir: Path) -> None:
    """Compute multi-SF summary stats (mean, median, p95, std), plot 5 charts, write RESULTS.md."""
    df = _load_scale_frames(results_dir)
    if "cache_hit_rate" not in df.columns:
        df["cache_hit_rate"] = 0.0

    summary = (
        df.groupby(["sf", "backend"])
        .agg(
            time_mean=("elapsed_s", "mean"),
            time_median=("elapsed_s", "median"),
            time_p95=("elapsed_s", _p95),
            time_std=("elapsed_s", "std"),
            db_queries_mean=("db_queries", "mean"),
            db_queries_median=("db_queries", "median"),
            db_queries_p95=("db_queries", _p95),
            db_queries_std=("db_queries", "std"),
            rows_scanned_mean=("rows_scanned", "mean"),
            rows_scanned_median=("rows_scanned", "median"),
            rows_scanned_p95=("rows_scanned", _p95),
            rows_scanned_std=("rows_scanned", "std"),
            cache_hit_rate_mean=("cache_hit_rate", "mean"),
            success_rate=("success", "mean"),
        )
        .reset_index()
    )
    summary.to_csv(results_dir / "summary.csv", index=False)

    # Chart 1: Speedup by scale factor
    piv_time = summary.pivot(index="sf", columns="backend", values="time_mean")
    if "direct" in piv_time.columns and "agentq" in piv_time.columns:
        speedups = piv_time["direct"] / piv_time["agentq"]
        fig, ax = plt.subplots(figsize=(6, 4))
        ax.bar([f"SF {s}" for s in speedups.index], speedups.values)
        ax.axhline(1.0, color="gray", linestyle="--", linewidth=1)
        ax.set_title("AgentQ Speedup over Direct by Scale Factor")
        ax.set_ylabel("Speedup (Direct Time / AgentQ Time)")
        plt.tight_layout()
        plt.savefig(results_dir / "speedup_by_sf.png", dpi=150)
        plt.close(fig)

    # Chart 2: Rows scanned by scale factor
    piv_rows = summary.pivot(index="sf", columns="backend", values="rows_scanned_mean")
    fig, ax = plt.subplots(figsize=(7, 4))
    piv_rows.plot(kind="bar", ax=ax)
    ax.set_title("Mean Rows Scanned per Task by Scale Factor")
    ax.set_ylabel("Rows Scanned")
    ax.set_xlabel("Scale Factor")
    plt.xticks(rotation=0)
    plt.tight_layout()
    plt.savefig(results_dir / "rows_scanned.png", dpi=150)
    plt.close(fig)

    # Chart 3: Route mix (AgentQ)
    aq_df = df[df["backend"] == "agentq"]
    route_counts: Counter[str] = Counter()
    for r_list in aq_df["routes"]:
        if isinstance(r_list, list):
            route_counts.update(r_list)
    if route_counts:
        fig, ax = plt.subplots(figsize=(7, 4))
        labels = list(route_counts.keys())
        vals = [route_counts[k] for k in labels]
        ax.bar(labels, vals)
        ax.set_title("AgentQ Probe Route Mix")
        ax.set_ylabel("Probe Count")
        plt.xticks(rotation=25, ha="right")
        plt.tight_layout()
        plt.savefig(results_dir / "route_mix.png", dpi=150)
        plt.close(fig)

    # Chart 4: Error vs. CI coverage
    acc_csv = results_dir / "accuracy_ci.csv"
    acc_summary_path = results_dir / "accuracy_summary.json"
    acc_summary: dict = {}
    if acc_summary_path.exists():
        acc_summary = json.loads(acc_summary_path.read_text(encoding="utf-8"))
    if acc_csv.exists():
        acc_df = pd.read_csv(acc_csv)
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        axes[0].hist(acc_df["rel_error_pct"].clip(upper=100), bins=15, edgecolor="black")
        axes[0].set_title("Sample Relative Error (%)")
        axes[0].set_xlabel("Relative Error % (clipped at 100)")
        axes[0].set_ylabel("Count")

        ci_valid = acc_df["in_ci_95"].dropna().astype(bool)
        in_cnt = int(ci_valid.sum())
        out_cnt = int(len(ci_valid) - in_cnt)
        axes[1].bar(["Inside 95% CI", "Outside 95% CI"], [in_cnt, out_cnt])
        cov = acc_summary.get("ci_95_coverage", 0)
        axes[1].set_title(f"95% CI Coverage ({in_cnt}/{len(ci_valid)} = {cov:.1%})")
        plt.tight_layout()
        plt.savefig(results_dir / "error_vs_ci.png", dpi=150)
        plt.close(fig)

    # Chart 5: Ablation bars
    abl_csv = results_dir / "ablation.csv"
    abl_df: pd.DataFrame | None = None
    if abl_csv.exists():
        abl_df = pd.read_csv(abl_csv)
        fig, axes = plt.subplots(1, 2, figsize=(10, 4))
        axes[0].bar(abl_df["variant"], abl_df["time_mean"])
        axes[0].set_title("Ablation: Mean Task Time (s)")
        axes[0].tick_params(axis="x", rotation=25)
        axes[1].bar(abl_df["variant"], abl_df["rows_scanned_mean"])
        axes[1].set_title("Ablation: Mean Rows Scanned")
        axes[1].tick_params(axis="x", rotation=25)
        plt.tight_layout()
        plt.savefig(results_dir / "ablation_bars.png", dpi=150)
        plt.close(fig)

    # Load metadata files
    metas = []
    for mp in sorted(results_dir.glob("meta_sf*.json")):
        metas.append(json.loads(mp.read_text(encoding="utf-8")))

    sfs_present = sorted(df["sf"].unique().tolist())
    lines = [
        "# AgentQ Evaluation Results",
        "",
        f"**Scale factors evaluated:** {sfs_present}",
        "",
        "## 1. Multi-Scale Summary (Mean, Median, P95, Std Dev)",
        "",
        _df_to_markdown(summary),
        "",
        "## 2. Route Distribution",
        "",
        f"- **Total AgentQ probes:** {sum(route_counts.values())}",
        f"- **Route counts:** {dict(route_counts)}",
        "",
    ]

    if acc_summary:
        lines.extend(
            [
                "## 3. Approximation Accuracy & 95% CI Coverage",
                "",
                f"- **Comparisons (sample vs exact):** {acc_summary.get('n_comparisons')}",
                f"- **Mean relative error:** {acc_summary.get('mean_rel_error_pct')}%",
                f"- **Median relative error:** {acc_summary.get('median_rel_error_pct')}%",
                f"- **P95 relative error:** {acc_summary.get('p95_rel_error_pct')}%",
                f"- **95% CI coverage:** {acc_summary.get('ci_95_coverage'):.1%}",
                (
                    f"- **Groups flagged (< 30 sampled rows):** "
                    f"{acc_summary.get('low_conf_groups_flagged')}/"
                    f"{acc_summary.get('total_groups')} "
                    f"({acc_summary.get('low_conf_group_rate'):.1%})"
                ),
                "",
            ]
        )

    if abl_df is not None:
        lines.extend(
            [
                "## 4. Ablation Study (SF 0.1, 3 reps)",
                "",
                _df_to_markdown(abl_df),
                "",
            ]
        )

    lines.extend(
        [
            "## 5. Live LLM Agent Run (Phase 11 Note)",
            "",
            "- Phase 11 is configured for a local open model (`LLM_PROVIDER=ollama`, "
            "`OLLAMA_MODEL=qwen2.5-coder:7b`) with JSON-action fallback and a pre-flight "
            "connectivity check (`check_ollama_ready`). On this machine, Ollama was not "
            "installed/running, so live LLM runs could not execute; mocked Ollama & Anthropic "
            "agent loops are verified in `tests/unit/test_agent_mocked.py`. Note that a 7B "
            "local open model typically requires more turns/retries and has lower SQL accuracy "
            "than a frontier model.",
            "",
            "## 6. Threats to Validity",
            "",
            "- **Single-node SQLite engine:** SQLite uses nested-loop joins (no hash joins), "
            "making unfiltered 4-way/5-way joins at SF 5 very slow; results on PostgreSQL or "
            "DuckDB with hash joins would show different absolute latencies.",
            "- **Deterministic replay traces:** Multi-scale benchmarks use deterministic replay "
            "traces from `agent/tasks.yaml` rather than live LLM calls, which isolates gateway "
            "performance from LLM variance but does not capture adaptive LLM query reformulation.",
            "- **Pre-materialised 5% samples:** Sampling accuracy degrades on high-cardinality "
            "`GROUP BY` queries with small groups (`< 30` rows, flagged in "
            "`low_confidence_groups`).",
            "",
            "## 7. Figures",
            "",
            "- `speedup_by_sf.png`",
            "- `rows_scanned.png`",
            "- `route_mix.png`",
            "- `error_vs_ci.png`",
            "- `ablation_bars.png`",
            "",
        ]
    )

    if metas:
        lines.extend(["## 8. Run Metadata", "", "```json", json.dumps(metas, indent=2), "```", ""])

    (results_dir / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[analyse] Wrote summary.csv, charts, and RESULTS.md to {results_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse AgentQ evaluation results.")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    analyse_results(args.out_dir)


if __name__ == "__main__":
    main()
