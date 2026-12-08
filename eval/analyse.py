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
    if "status" not in df.columns:
        df["status"] = "ok"
    else:
        df["status"] = df["status"].fillna("ok")
    df["is_timeout"] = (df["status"] == "timeout").astype(float)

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
            timeout_rate=("is_timeout", "mean"),
            success_rate=("success", "mean"),
        )
        .reset_index()
    )
    summary.to_csv(results_dir / "summary.csv", index=False)

    # Headline comparison per scale factor: completed-on-both vs all-capped
    headline_rows: list[dict[str, object]] = []
    timeout_notes: list[str] = []
    for sf_val, sf_df in df.groupby("sf"):
        all_tasks = sorted(sf_df["task_id"].unique().tolist())
        # A task is "completed on both" if it has status=='ok' on both direct and agentq
        ok_direct = set(
            sf_df[(sf_df["backend"] == "direct") & (sf_df["status"] == "ok")]["task_id"]
        )
        ok_agentq = set(
            sf_df[(sf_df["backend"] == "agentq") & (sf_df["status"] == "ok")]["task_id"]
        )
        to_direct = sorted(
            sf_df[(sf_df["backend"] == "direct") & (sf_df["status"] == "timeout")][
                "task_id"
            ].unique()
        )
        to_agentq = sorted(
            sf_df[(sf_df["backend"] == "agentq") & (sf_df["status"] == "timeout")][
                "task_id"
            ].unique()
        )
        completed_tasks = (ok_direct & ok_agentq) - set(to_direct) - set(to_agentq)
        timed_out_tasks = set(to_direct) | set(to_agentq)

        comp_df = sf_df[sf_df["task_id"].isin(completed_tasks)]
        d_comp = comp_df[comp_df["backend"] == "direct"]
        a_comp = comp_df[comp_df["backend"] == "agentq"]

        d_all = sf_df[sf_df["backend"] == "direct"]
        a_all = sf_df[sf_df["backend"] == "agentq"]

        d_t_comp = float(d_comp["elapsed_s"].mean()) if len(d_comp) else 0.0
        a_t_comp = float(a_comp["elapsed_s"].mean()) if len(a_comp) else 0.0
        sp_comp = (d_t_comp / a_t_comp) if a_t_comp > 0 else 0.0

        d_t_all = float(d_all["elapsed_s"].mean()) if len(d_all) else 0.0
        a_t_all = float(a_all["elapsed_s"].mean()) if len(a_all) else 0.0
        sp_all = (d_t_all / a_t_all) if a_t_all > 0 else 0.0

        d_r_comp = float(d_comp["rows_scanned"].mean()) if len(d_comp) else 0.0
        a_r_comp = float(a_comp["rows_scanned"].mean()) if len(a_comp) else 0.0
        rr_comp = ((d_r_comp - a_r_comp) / d_r_comp * 100.0) if d_r_comp > 0 else 0.0

        to_desc_parts = []
        if to_direct:
            to_desc_parts.append(f"direct: {to_direct}")
        if to_agentq:
            to_desc_parts.append(f"agentq: {to_agentq}")
        to_desc = "; ".join(to_desc_parts) if to_desc_parts else "none"

        headline_rows.append(
            {
                "sf": sf_val,
                "n_tasks_compared": len(completed_tasks),
                "n_tasks_timed_out": len(timed_out_tasks),
                "direct_time_completed_s": round(d_t_comp, 4),
                "agentq_time_completed_s": round(a_t_comp, 4),
                "speedup_completed": round(sp_comp, 2),
                "speedup_all_capped": round(sp_all, 2),
                "direct_rows_completed": round(d_r_comp, 1),
                "agentq_rows_completed": round(a_r_comp, 1),
                "rows_reduction_completed_pct": round(rr_comp, 1),
                "timed_out_tasks": to_desc,
            }
        )
        timeout_notes.append(f"SF {sf_val}: {len(timed_out_tasks)}/{len(all_tasks)} timed out")

    headline_df = pd.DataFrame(headline_rows)
    headline_df.to_csv(results_dir / "headline_comparison.csv", index=False)

    # Chart 1: Speedup by scale factor (using speedup_completed + timeout note)
    if len(headline_df):
        fig, ax = plt.subplots(figsize=(7, 4.4))
        x_labels = [f"SF {s}" for s in headline_df["sf"]]
        bars = ax.bar(x_labels, headline_df["speedup_completed"])
        ax.axhline(1.0, color="gray", linestyle="--", linewidth=1)
        for bar, sp in zip(bars, headline_df["speedup_completed"], strict=True):
            ax.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + 0.05,
                f"{sp:.2f}x",
                ha="center",
                va="bottom",
                fontsize=9,
            )
        ax.set_ylim(0, float(headline_df["speedup_completed"].max()) * 1.18)
        ax.set_title("AgentQ Speedup over Direct (Completed Tasks on Both Backends)")
        ax.set_ylabel("Speedup (Direct Mean Time / AgentQ Mean Time)")
        fig.text(
            0.5,
            0.01,
            "Timeouts excluded from speedup_completed: " + " | ".join(timeout_notes),
            ha="center",
            fontsize=8,
            color="#4a5568",
        )
        plt.tight_layout(rect=(0, 0.05, 1, 1))
        plt.savefig(results_dir / "speedup_by_sf.png", dpi=150)
        plt.close(fig)

    # Chart 2: Rows scanned by scale factor (completed tasks on both backends)
    if len(headline_df):
        fig, ax = plt.subplots(figsize=(7, 4))
        piv_rows = headline_df.set_index("sf")[
            ["agentq_rows_completed", "direct_rows_completed"]
        ].rename(
            columns={
                "agentq_rows_completed": "agentq",
                "direct_rows_completed": "direct",
            }
        )
        piv_rows.plot(kind="bar", ax=ax)
        ax.set_title("Mean Estimated Rows Scanned per Task (Completed on Both Backends)")
        ax.set_ylabel("Estimated Rows Scanned")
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
        axes[1].set_title("Ablation: Mean Estimated Rows Scanned")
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
        (
            "## 1. Headline Speedup & Estimated Rows-Scanned Reduction "
            "(Completed on Both vs All-Capped)"
        ),
        "",
        _df_to_markdown(headline_df),
        "",
        f"> **Timeout summary:** {' | '.join(timeout_notes)}",
        "",
        "### How rows scanned is estimated",
        "",
        "The `rows_scanned` columns in `summary.csv` and `headline_comparison.csv` report "
        "**estimated rows scanned** from `CostEstimator` (`agentq/planner/cost.py` using "
        "`EXPLAIN QUERY PLAN` and table row counts), not a runtime operator counter: a full-table "
        "`SCAN` counts the table's row count, a primary-key lookup counts `1`, a secondary-index "
        "search counts `5%` of the table, approximate queries count the sampled rows, and the same "
        "estimator is used for both backends.",
        "",
        "## 2. Full Multi-Scale Summary (All Runs: Mean, Median, P95, Std Dev)",
        "",
        _df_to_markdown(summary),
        "",
        "> **Column note (`summary.csv` & `headline_comparison.csv`):** `rows_scanned_mean`, "
        "`rows_scanned_median`, `rows_scanned_p95`, `rows_scanned_std`, `direct_rows_completed`, "
        "`agentq_rows_completed`, and `rows_reduction_completed_pct` all measure **estimated rows "
        "scanned**.",
        "",
        "## 3. Route Distribution",
        "",
        f"- **Total AgentQ probes:** {sum(route_counts.values())}",
        f"- **Route counts:** {dict(route_counts)}",
        "",
    ]

    if acc_summary:
        lines.extend(
            [
                "## 4. Approximation Accuracy & 95% CI Coverage",
                "",
                "- **Diagnosis (Before Fix):** Initially, `95% CI coverage` was `88.0%` and mean "
                "relative error was `19.27%` (median `2.98%`). Breakdown by task showed "
                "`T06_region_revenue_join` (`lineitem ⋈ orders ⋈ customer ⋈ nation ⋈ region`) had "
                "`95.25%` error and `0%` CI coverage because `customer` was also rewritten to "
                "`agentq_customer_s05` (5% on `c_custkey`, independent of `o_orderkey`), "
                "compounding the sample rate to `0.05 * 0.05 = 0.0025` (0.25%), while small "
                "groups (`n < 30`) used `z=1.96` instead of Student's `t`.",
                "- **Fix Applied:** Enforced a single independent sample root per join graph "
                "(`lineitem`/`orders` on `orderkey`, keeping `customer` full) and widened CIs for "
                "`n < 30` using Student's `t` critical values.",
                f"- **After Fix ({acc_summary.get('n_comparisons')} comparisons):** "
                f"mean relative error = **{acc_summary.get('mean_rel_error_pct')}%**, "
                f"median = **{acc_summary.get('median_rel_error_pct')}%**, "
                f"P95 = **{acc_summary.get('p95_rel_error_pct')}%**, "
                f"95% CI coverage = **{acc_summary.get('ci_95_coverage'):.1%}**, "
                f"groups flagged (`< 30` sampled rows) = "
                f"**{acc_summary.get('low_conf_groups_flagged')}/{acc_summary.get('total_groups')} "
                f"({acc_summary.get('low_conf_group_rate'):.1%})**.",
                "",
            ]
        )

    if abl_df is not None:
        lines.extend(
            [
                "## 5. Ablation Study (SF 0.1, 3 reps)",
                "",
                _df_to_markdown(abl_df),
                "",
            ]
        )

    llm_csv = results_dir / "eval_llm.csv"
    if llm_csv.exists():
        llm_df = pd.read_csv(llm_csv)
        llm_summary = (
            llm_df.groupby("backend")
            .agg(
                time_mean=("elapsed_s", "mean"),
                db_queries_mean=("db_queries", "mean"),
                rows_scanned_mean=("rows_scanned", "mean"),
                turns_mean=("steps", "mean"),
                tokens_mean=("tokens_used", "mean"),
                hints_received_sum=("hints_received", "sum"),
                hints_acted_on_sum=("hints_acted_on", "sum"),
                success_rate=("success", "mean"),
            )
            .reset_index()
        )
        llm_probes_path = results_dir / "llm_probes.jsonl"
        llm_routes: Counter[str] = Counter()
        if llm_probes_path.exists():
            for ln in llm_probes_path.read_text(encoding="utf-8").splitlines():
                if ln.strip():
                    rec = json.loads(ln)
                    if rec.get("backend") == "agentq":
                        llm_routes[str(rec.get("route", "unknown"))] += 1
        lines.extend(
            [
                "## 6. Live LLM Agent Run (`qwen2.5-coder:7b` via Ollama, SF 0.1)",
                "",
                _df_to_markdown(llm_summary),
                "",
                f"- **AgentQ LLM probe route mix:** {dict(llm_routes)}",
                "- **Note:** Phase 11 used a local 7B open model (`qwen2.5-coder:7b`, "
                "`temperature=0`, `seed=42`); frontier models typically achieve higher single-shot "
                "SQL accuracy with fewer turns.",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "## 6. Live LLM Agent Run (Phase 11 Note)",
                "",
                "- Configured for `LLM_PROVIDER=ollama` (`OLLAMA_MODEL=qwen2.5-coder:7b`). "
                "Run `eval/run_eval.py --mode llm --reps 3` to populate `eval_llm.csv`.",
                "",
            ]
        )
    lines.extend(
        [
            "## 7. Threats to Validity",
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
            "## 8. Figures",
            "",
            f"- `speedup_by_sf.png` — uses `speedup_completed` ({' | '.join(timeout_notes)})",
            (
                "- `rows_scanned.png` — mean estimated rows scanned per task "
                "(completed on both backends)"
            ),
            "- `route_mix.png`",
            "- `error_vs_ci.png`",
            "- `ablation_bars.png`",
            "",
        ]
    )

    if metas:
        lines.extend(["## 9. Run Metadata", "", "```json", json.dumps(metas, indent=2), "```", ""])

    (results_dir / "RESULTS.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[analyse] Wrote summary.csv, charts, and RESULTS.md to {results_dir}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse AgentQ evaluation results.")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    analyse_results(args.out_dir)


if __name__ == "__main__":
    main()
