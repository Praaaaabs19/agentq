"""Results page: display benchmark tables and evaluation charts."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import streamlit as st

RESULTS_DIR = Path("eval/results")

st.title("Evaluation Results")

headline_path = RESULTS_DIR / "headline_comparison.csv"
if headline_path.exists():
    st.subheader("Headline Multi-Scale Comparison (Completed on Both Backends)")
    raw_df = pd.read_csv(headline_path)
    display_df = pd.DataFrame(
        {
            "Scale": raw_df["sf"].apply(lambda v: f"SF {v}"),
            "Tasks compared": raw_df["n_tasks_compared"].apply(lambda v: f"{int(v):,}"),
            "Timed out": raw_df["n_tasks_timed_out"].apply(lambda v: f"{int(v):,}"),
            "Direct mean (s)": raw_df["direct_time_completed_s"].apply(lambda v: f"{v:,.2f}"),
            "AgentQ mean (s)": raw_df["agentq_time_completed_s"].apply(lambda v: f"{v:,.2f}"),
            "Speedup": raw_df["speedup_completed"].apply(lambda v: f"{v:,.2f}×"),
            "Fewer est. rows": raw_df["rows_reduction_completed_pct"].apply(
                lambda v: f"{v:,.1f}%"
            ),
        }
    )
    st.dataframe(display_df, use_container_width=True, hide_index=True)
    st.caption(
        "Note: Fewer est. rows measures **estimated rows scanned** "
        "(computed from EXPLAIN QUERY PLAN and table row counts using the same estimator "
        "for both backends)."
    )
else:
    st.warning(f"`{headline_path}` not found. Run `uv run python eval/analyse.py` first.")

st.divider()
st.subheader("Benchmark Figures")

charts = [
    (
        "speedup_by_sf.png",
        (
            "Speedup of AgentQ over Direct on tasks completed by both backends "
            "at SF 0.1, SF 1, and SF 5."
        ),
    ),
    (
        "rows_scanned.png",
        "Mean estimated rows scanned per task for AgentQ vs Direct on completed tasks.",
    ),
    (
        "route_mix.png",
        (
            "Distribution of AgentQ probe routes "
            "(exact, sample, cache, partial-cache, schema, sandbox)."
        ),
    ),
    (
        "error_vs_ci.png",
        (
            "Sample relative error distribution and 95% confidence interval coverage "
            "after the single-root-sample fix."
        ),
    ),
    (
        "ablation_bars.png",
        (
            "4-way ablation comparing mean task time and mean estimated rows scanned "
            "with each component disabled."
        ),
    ),
]

for filename, caption in charts:
    img_path = RESULTS_DIR / filename
    if img_path.exists():
        st.image(str(img_path), caption=caption, use_container_width=True)
    else:
        st.info(f"Missing chart: `{img_path}`")
