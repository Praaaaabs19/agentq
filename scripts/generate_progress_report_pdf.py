"""Generate a multi-page PDF progress report for AgentQ from verified repo & eval artifacts."""
# ruff: noqa: E501

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.image as mpimg  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.backends.backend_pdf import PdfPages  # noqa: E402


def _new_page() -> tuple[plt.Figure, plt.Axes]:
    fig = plt.figure(figsize=(8.5, 11.0))
    ax = fig.add_axes((0.06, 0.05, 0.88, 0.90))
    ax.axis("off")
    return fig, ax


def _add_header(ax: plt.Axes, title: str, page_num: int) -> None:
    ax.text(0.0, 0.985, title, fontsize=15, fontweight="bold", va="top", color="#1a202c")
    ax.plot([0.0, 1.0], [0.958, 0.958], color="#2b6cb0", linewidth=1.5, transform=ax.transAxes)
    ax.text(
        1.0,
        0.005,
        f"AgentQ Progress Report  |  Page {page_num}",
        fontsize=8.5,
        color="#718096",
        ha="right",
        va="bottom",
    )


def _draw_table(
    ax: plt.Axes,
    headers: list[str],
    rows: list[list[str]],
    *,
    y_top: float,
    row_h: float = 0.028,
    col_widths: list[float] | None = None,
    font_size: float = 8.0,
) -> float:
    n_cols = len(headers)
    if col_widths is None:
        col_widths = [1.0 / n_cols] * n_cols
    x_starts = [0.0]
    for w in col_widths[:-1]:
        x_starts.append(x_starts[-1] + w)

    y = y_top
    ax.add_patch(
        plt.Rectangle((0.0, y - row_h), 1.0, row_h, facecolor="#2b6cb0", edgecolor="none")
    )
    for x, _w, h in zip(x_starts, col_widths, headers, strict=True):
        ax.text(
            x + 0.008,
            y - row_h / 2,
            h,
            fontsize=font_size,
            fontweight="bold",
            color="white",
            va="center",
        )
    y -= row_h

    for idx, r in enumerate(rows):
        bg = "#f7fafc" if idx % 2 == 0 else "#edf2f7"
        ax.add_patch(
            plt.Rectangle((0.0, y - row_h), 1.0, row_h, facecolor=bg, edgecolor="#cbd5e0", lw=0.4)
        )
        for x, val in zip(x_starts, r, strict=True):
            ax.text(x + 0.008, y - row_h / 2, val, fontsize=font_size, color="#2d3748", va="center")
        y -= row_h
    return y


def build_pdf(out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with PdfPages(out_path) as pdf:
        # ---------------- PAGE 1: Overview & Timeline ----------------
        fig, ax = _new_page()
        ax.text(
            0.0,
            0.97,
            "AgentQ: Agent-Native Query-Processing Gateway",
            fontsize=19,
            fontweight="bold",
            color="#1a365d",
            va="top",
        )
        ax.text(
            0.0,
            0.935,
            "Progress Report: From Initial Prototype (Phases 1-9) to Full Evaluation (Phases 10-14)",
            fontsize=10.5,
            color="#4a5568",
            va="top",
        )
        ax.plot([0.0, 1.0], [0.912, 0.912], color="#2b6cb0", lw=2, transform=ax.transAxes)

        exec_summary = (
            "Executive Summary\n"
            "• Goal: Build an intelligent gateway between LLM agents and an RDBMS (SQLite; "
            "PostgreSQL support planned)\n  to cut latency, DB queries, and estimated rows scanned "
            "for exploratory, repetitive, and what-if workloads.\n"
            "• Current State: Complete prototype with 45 passing tests (make test), ruff + mypy "
            "clean (make lint),\n  multi-scale replay benchmarks (SF 0.1, SF 1, SF 5), and live "
            "Ollama LLM evaluation (72/72 runs).\n"
            "• Key Results:\n"
            "  - SF 0.1 & SF 1.0 (5 reps): 2.27x and 2.56x faster than direct SQLite; 60.3% and "
            "60.5% fewer estimated\n    rows scanned (100.0% success on both backends).\n"
            "  - SF 5.0 (3 reps): 1.84x speedup and 61.0% fewer estimated rows scanned on the 10 "
            "tasks both backends\n    completed (T01 and T06 timed out at 300 s on both backends).\n"
            "  - Live Ollama LLM (qwen2.5-coder:7b, 3 reps, n=72): ~37% fewer DB queries (1.72 vs "
            "2.72) and ~23%\n    fewer turns (2.81 vs 3.64) on average (fewer in every rep); time "
            "varied by rep, ~7% less on\n    average (14.43 s vs 15.48 s); success rate 75.0% "
            "(agentq) vs 75.0% (direct).\n"
            "  - Accuracy Fix: Single-root-sample rule + Student's t CIs cut mean error to "
            "3.27% (median 1.96%)\n    and raised 95% CI coverage to 94.67%.\n"
            "  - Note: Estimated rows scanned is used throughout (estimated from query plans; see Page 6)."
        )
        ax.text(
            0.0,
            0.89,
            exec_summary,
            fontsize=9.0,
            color="#2d3748",
            va="top",
            linespacing=1.42,
        )

        ax.text(
            0.0,
            0.555,
            "Project Timeline: How It Started -> Where It Is Now",
            fontsize=12.5,
            fontweight="bold",
            color="#1a202c",
            va="top",
        )
        timeline_rows = [
            ["Phases 1-2", "7c5a979, 380e3ac", "Done", "Repo, DuckDB TPC-H loader, SQLiteAdapter, /health, /schema, /probe, /metrics"],
            ["Phase 3", "506a95a", "Done", "sqlglot AST normalizer, shape hashing, LRU+TTL MemoryCache, /cache/invalidate"],
            ["Phase 4", "7c3e944", "Done", "5% correlated sample rewrite (agentq_*_s05), scale-up, CLT CIs, exact fallbacks"],
            ["Phase 5", "326fb2f", "Done", "Query decomposition, join-subtree materialisation (partial-cache), subsumption"],
            ["Phase 6", "450cf06", "Done", "SandboxManager: sqlglot DML validation + always-rolled-back what-if transactions"],
            ["Phase 7", "39a2d7b", "Done", "Fuzzy did_you_mean hints, syntax/cost hints, auto_fix, 6-step worked example"],
            ["Phases 8-9", "30eaa14, 5c29892", "Done", "Direct vs AgentQ backends, 12 TPC-H tasks, replay harness, Redis/Postgres, README"],
            ["Phase 10", "55468b9", "Done", "SF 0.1 (5 reps), SF 1 (5 reps), and SF 5 (3 reps) evaluations completed & analysed"],
            ["Phase 11", "1559d78", "Done", "Live Ollama qwen2.5-coder:7b evaluation completed (72/72 runs, 3 reps on SF 0.1)"],
            ["Phase 12", "e2caa04, c0a393f", "Done", "Exact-vs-sample accuracy (94.67% CI cov, 3.27% mean err) & 4-way ablation"],
            ["Phase 13", "87f1328", "Done", "8-thread concurrent cache test, RLock thread-safety, memory budget, timeout, sandbox"],
            ["Phase 14+", "5efa1ff, 55468b9", "Done", "DuckDB ground truth (SF 0.1/1/5), speedup_completed, estimated-rows labelling"],
        ]
        _draw_table(
            ax,
            ["Milestone", "Commit(s)", "Status", "Key Deliverable"],
            timeline_rows,
            y_top=0.520,
            row_h=0.034,
            col_widths=[0.13, 0.17, 0.09, 0.61],
            font_size=7.6,
        )
        ax.text(
            1.0,
            0.005,
            "AgentQ Progress Report  |  Page 1",
            fontsize=8.5,
            color="#718096",
            ha="right",
            va="bottom",
        )
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- PAGE 2: Architecture & Problem Mapping ----------------
        fig, ax = _new_page()
        _add_header(ax, "Architecture & Four Problems Solved", 2)

        arch_text = (
            "Query Flow\n"
            "  Agent  -->  (1) Probe API (FastAPI)  -->  (2) Query Planner (sqlglot)  <-->  (3) Shared Cache\n"
            "                                                |\n"
            "                    +---------------------------+---------------------------+\n"
            "                    v                           v                           v\n"
            "          (4a) Approximate Engine     (4b) Exact Engine          (5) Sandbox Manager\n"
            "             (5% Sample + CIs)         (Timeout + Cap)          (Rolled-Back Tx)\n"
            "                    +---------------------------+---------------------------+\n"
            "                                                v\n"
            "                            SQLite (primary) / PostgreSQL (optional)\n"
            "                                                |\n"
            "                                                v\n"
            "                            (6) Hint & Feedback Envelope  -->  Agent\n"
        )
        ax.text(
            0.0,
            0.93,
            arch_text,
            fontsize=8.2,
            family="monospace",
            color="#1a202c",
            va="top",
            bbox={"boxstyle": "round,pad=0.6", "facecolor": "#edf2f7", "edgecolor": "#cbd5e0"},
        )

        prob_rows = [
            [
                "1. Repeated work",
                "sqlglot AST normalization, join-subtree materialisation (FragmentStore),\n"
                "and numeric/conjunctive filter subsumption (route: cache | partial-cache).",
            ],
            [
                "2. Too much exactness",
                "explore mode rewrites fact tables to correlated 5% samples (agentq_*_s05),\n"
                "scales COUNT/SUM, computes 95% Student-t/CLT CIs, escalates MIN/MAX/small tables.",
            ],
            [
                "3. No safe what-if",
                "what-if mode validates DML via sqlglot (blocks DDL/ATTACH/PRAGMA), executes\n"
                "in a dedicated transaction, and always runs ROLLBACK in finally.",
            ],
            [
                "4. Agents work blind",
                "Startup SchemaFactsStore answers schema queries in 0 DB queries; errors return\n"
                "fuzzy did_you_mean column/table suggestions, schema summaries, and cost hints.",
            ],
        ]
        ax.text(
            0.0,
            0.60,
            "How AgentQ Addresses the Four Core Problems",
            fontsize=12,
            fontweight="bold",
            color="#1a202c",
            va="top",
        )
        _draw_table(
            ax,
            ["Problem", "AgentQ Mechanism"],
            prob_rows,
            y_top=0.565,
            row_h=0.075,
            col_widths=[0.24, 0.76],
            font_size=8.2,
        )

        ax.text(
            0.0,
            0.23,
            "Worked Example Verification (scripts/demo_worked_example.py)",
            fontsize=11.5,
            fontweight="bold",
            color="#1a202c",
            va="top",
        )
        demo_rows = [
            ["1. Schema discovery", "schema", "schema", "0", "0.06 ms"],
            ["2. Avg delay per nation (explore)", "sample", "approximate", "1", "161.02 ms"],
            ["3. Three filter variations (AIR/R/date)", "partial-cache", "cached-approximate", "0", "5.20-8.63 ms"],
            ["4. What-if +1 day delay (sandbox)", "sandbox", "sandbox", "2", "17.74 ms"],
            ["5a / 5b. Final check (exact -> repeat)", "exact -> cache", "exact -> cached-exact", "1 -> 0", "732.50 -> 1.62 ms"],
            ["6. Misspelt column (l_recieptdate)", "exact (error)", "did_you_mean: l_receiptdate", "1", "1.26 ms"],
        ]
        y_end = _draw_table(
            ax,
            ["Step", "Route", "Label / Hint", "DB Qs", "Latency"],
            demo_rows,
            y_top=0.195,
            row_h=0.026,
            col_widths=[0.34, 0.16, 0.28, 0.08, 0.14],
            font_size=7.8,
        )
        ax.text(
            0.0,
            y_end - 0.012,
            "(single run; timings vary between runs)",
            fontsize=8.0,
            style="italic",
            color="#4a5568",
            va="top",
        )
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- PAGE 3: Multi-Scale Benchmark Results ----------------
        fig, ax = _new_page()
        _add_header(ax, "Multi-Scale Benchmark Results (SF 0.1, SF 1.0, and SF 5.0)", 3)

        sf_rows = [
            ["0.1", "agentq (12/12 ok)", "0.094", "0.036", "2.27x", "2.27x", "101,586", "60.3%", "0/12"],
            ["0.1", "direct (12/12 ok)", "0.213", "0.059", "-", "-", "255,611", "-", "0/12"],
            ["1.0", "agentq (12/12 ok)", "1.118", "0.340", "2.56x", "2.56x", "1,005,542", "60.5%", "0/12"],
            ["1.0", "direct (12/12 ok)", "2.859", "0.724", "-", "-", "2,547,086", "-", "0/12"],
            ["5.0", "agentq (10/12 ok)", "28.941*", "12.755", "1.84x", "1.27x", "5,961,340*", "61.0%", "2/12"],
            ["5.0", "direct (10/12 ok)", "53.219*", "17.875", "-", "-", "15,275,136*", "-", "2/12"],
        ]
        _draw_table(
            ax,
            ["SF", "Backend", "Mean(s)", "Med(s)", "Spd(Comp)", "Spd(All)", "Est. Rows", "Rows Red.", "Timed Out"],
            sf_rows,
            y_top=0.935,
            row_h=0.032,
            col_widths=[0.06, 0.19, 0.09, 0.09, 0.10, 0.09, 0.14, 0.12, 0.12],
            font_size=7.4,
        )
        ax.text(
            0.0,
            0.735,
            "*SF 5.0 completed-task summary: 1.84x speedup and 61.0% fewer estimated rows scanned on "
            "the 10 tasks both backends\n completed (3 reps each); T01 and T06 timed out at 300 s on "
            "both backends. Estimated rows scanned is computed from\n query plans (EXPLAIN QUERY PLAN + "
            "table row counts), and the same estimator is used for both backends.",
            fontsize=8.0,
            color="#4a5568",
            va="top",
            linespacing=1.35,
        )

        img1 = mpimg.imread("eval/results/speedup_by_sf.png")
        img2 = mpimg.imread("eval/results/rows_scanned.png")
        ax1 = fig.add_axes((0.06, 0.36, 0.43, 0.31))
        ax1.imshow(img1)
        ax1.axis("off")
        ax2 = fig.add_axes((0.51, 0.36, 0.43, 0.31))
        ax2.imshow(img2)
        ax2.axis("off")

        ax.text(
            0.0,
            0.32,
            "Key Multi-Scale Takeaways & Ground-Truth Note\n"
            "• AgentQ achieves 2.27x speedup (SF 0.1), 2.56x (SF 1.0), and 1.84x (SF 5.0) with "
            "60.3%–61.0% fewer\n  estimated rows scanned across completed tasks.\n"
            "• Ground truth for SF 5 was computed with DuckDB, after DuckDB matched SQLite on all "
            "12 tasks at SF 0.1 and SF 1.\n"
            "• These speedups are measured on SQLite; a column-based engine (DuckDB) runs these "
            "queries hundreds to\n  thousands of times faster, and running agentq on DuckDB, with "
            "measured rather than estimated row counts,\n  is future work.",
            fontsize=8.8,
            color="#2d3748",
            va="top",
            linespacing=1.42,
        )
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- PAGE 4: Live LLM Evaluation (Ollama) ----------------
        fig, ax = _new_page()
        _add_header(ax, "Live LLM Agent Evaluation (Ollama qwen2.5-coder:7b, SF 0.1)", 4)

        llm_rows = [
            ["Rep 1 (n=12)", "agentq", "11.85 s", "1.42", "166,468", "2.50", "2,148", "1.17 / 0.42", "75.0% (9/12)"],
            ["Rep 1 (n=12)", "direct", "13.62 s", "2.42", "176,583", "3.33", "3,420", "0.00 / 0.00", "75.0% (9/12)"],
            ["Rep 2 (n=12)", "agentq", "19.04 s", "2.33", "164,793", "3.42", "5,030", "3.17 / 0.25", "75.0% (9/12)"],
            ["Rep 2 (n=12)", "direct", "17.08 s", "3.33", "176,583", "4.25", "4,785", "0.00 / 0.00", "75.0% (9/12)"],
            ["Rep 3 (n=12)", "agentq", "12.39 s", "1.42", "166,468", "2.50", "2,150", "1.17 / 0.42", "75.0% (9/12)"],
            ["Rep 3 (n=12)", "direct", "15.74 s", "2.42", "176,583", "3.33", "3,419", "0.00 / 0.00", "75.0% (9/12)"],
            ["3-rep mean (n=36)", "agentq", "14.43 s", "1.72", "165,910", "2.81", "3,110", "1.83 / 0.36", "75.0% (27/36)"],
            ["3-rep mean (n=36)", "direct", "15.48 s", "2.72", "176,583", "3.64", "3,875", "0.00 / 0.00", "75.0% (27/36)"],
        ]
        _draw_table(
            ax,
            ["Run", "Backend", "Time", "DB Qs", "Est. Rows", "Turns", "Tokens", "Hints (Rx/Act)", "Success"],
            llm_rows,
            y_top=0.942,
            row_h=0.027,
            col_widths=[0.17, 0.09, 0.09, 0.07, 0.10, 0.07, 0.08, 0.14, 0.19],
            font_size=7.3,
        )

        ax.text(
            0.0,
            0.69,
            "Live LLM Observations (3 reps, n=72 on SF 0.1)\n"
            "• Ollama (qwen2.5-coder:7b, temperature=0, seed=42) emitted tool calls as JSON objects\n"
            "  {\"name\": \"run_sql\", \"arguments\": {...}} in message content; AgentQ's Ollama loop\n"
            "  handles native tool_calls, {\"name\", \"arguments\"}, and {\"action\"} fallbacks.\n"
            "• In every rep, AgentQ needed fewer DB queries (30–41% fewer) and fewer turns (20–25%\n"
            "  fewer). Time and tokens depended on how the model behaved: in reps 1 and 3, AgentQ "
            "was\n  13–21% faster and used about 37% fewer tokens; in rep 2, the model took longer "
            "paths on\n  both backends, and AgentQ was 11% slower and used 5% more tokens. Averaged "
            "over 3 reps,\n  AgentQ took about 7% less time. Caches were cleared before every task, "
            "so no rep\n  benefited from an earlier one.\n"
            "• Task success rate: agentq = 75.0% (27/36), direct = 75.0% (27/36).\n"
            "• Note: Row counts are estimated rows scanned (estimated from query plans; see Page 6).",
            fontsize=8.3,
            color="#2d3748",
            va="top",
            linespacing=1.36,
        )

        img_route = mpimg.imread("eval/results/route_mix.png")
        ax_r = fig.add_axes((0.15, 0.08, 0.70, 0.34))
        ax_r.imshow(img_route)
        ax_r.axis("off")
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- PAGE 5: Accuracy Fix & Ablation ----------------
        fig, ax = _new_page()
        _add_header(ax, "Approximation Accuracy Fix & 4-Way Ablation", 5)

        acc_rows = [
            ["Before fix (z=1.96, multi-root sample)", "75", "19.271%", "2.980%", "94.818%", "88.0%", "6/63 (9.5%)"],
            ["After fix (Student-t, single-root sample)", "75", "3.273%", "1.960%", "10.484%", "94.7%", "5/63 (7.9%)"],
        ]
        _draw_table(
            ax,
            ["Configuration", "N", "Mean Err", "Median Err", "P95 Err", "95% CI Cov", "<30 Flagged"],
            acc_rows,
            y_top=0.935,
            row_h=0.036,
            col_widths=[0.32, 0.06, 0.11, 0.12, 0.11, 0.13, 0.15],
            font_size=7.6,
        )

        ax.text(
            0.0,
            0.83,
            "Root Cause & Fix: T06_region_revenue_join originally had 95.25% error and 0% CI coverage "
            "because both\nlineitem/orders (5% on orderkey) AND customer (independent 5% on custkey) were "
            "sampled, compounding to 0.25%.\nEnforcing a single independent sample root per join graph + "
            "Student's t CIs for n < 30 restored 94.7% coverage.",
            fontsize=8.5,
            color="#2d3748",
            va="top",
            linespacing=1.35,
        )

        img_err = mpimg.imread("eval/results/error_vs_ci.png")
        ax_e = fig.add_axes((0.06, 0.44, 0.88, 0.30))
        ax_e.imshow(img_err)
        ax_e.axis("off")

        img_abl = mpimg.imread("eval/results/ablation_bars.png")
        ax_a = fig.add_axes((0.06, 0.10, 0.88, 0.30))
        ax_a.imshow(img_abl)
        ax_a.axis("off")
        pdf.savefig(fig)
        plt.close(fig)

        # ---------------- PAGE 6: Robustness & Future Work ----------------
        fig, ax = _new_page()
        _add_header(ax, "Robustness Verification & Future Work", 6)

        rob_text = (
            "Robustness & Test Verification (make test && make lint)\n"
            "• 45 tests passed, 1 skipped (DuckDB extension-dir test in sandbox).\n"
            "• ruff check . and mypy agentq pass with 0 errors.\n"
            "• Concurrency: 8-thread concurrent session test verified thread-safety after adding "
            "threading.RLock\n  to MemoryCache and FragmentStore.\n"
            "• Memory & Timeouts: LRU byte-budget eviction verified; SQLite progress handler (1,000 VM "
            "ops) interrupts\n  slow queries cleanly and records status=timeout.\n"
            "• Sandbox Isolation: Checksum + row-count tests prove real DB tables are unchanged after "
            "destructive\n  what-if DML bursts and failed sandbox queries.\n\n"
            "Methodology & Future Work\n"
            "• Estimated rows scanned is computed from query plans (EXPLAIN QUERY PLAN + table row "
            "counts), using\n  the same estimator for both backends.\n"
            "• Ground truth for SF 5 was computed with DuckDB, after DuckDB matched SQLite on all 12 "
            "tasks at\n  SF 0.1 and SF 1.\n"
            "• These speedups are measured on SQLite; a column-based engine (DuckDB) runs these "
            "queries hundreds\n  to thousands of times faster, and running agentq on DuckDB, with "
            "measured rather than estimated\n  row counts, is future work."
        )
        ax.text(
            0.0,
            0.93,
            rob_text,
            fontsize=9.2,
            color="#2d3748",
            va="top",
            linespacing=1.48,
        )
        pdf.savefig(fig)
        plt.close(fig)


if __name__ == "__main__":
    out = Path("eval/results/AgentQ_Progress_Report.pdf")
    build_pdf(out)
    print(f"Wrote {out} ({out.stat().st_size:,} bytes)")
