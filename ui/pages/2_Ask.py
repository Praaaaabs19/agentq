"""Ask page: run the live Ollama LLM agent step by step through AgentQ."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import streamlit as st
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.backends import AgentQBackend  # noqa: E402
from agent.llm_agent import check_ollama_ready, run_llm_task  # noqa: E402
from eval.run_eval import _rows_match  # noqa: E402
from ui.common import (  # noqa: E402
    check_api_health,
    format_dataframe_numbers,
    get_agentq_url,
    label_badge,
    pretty_sql,
    route_badge,
)

TASKS_PATH = Path("agent/tasks.yaml")
GT_SF01_PATH = Path("eval/ground_truth/gt_sf0_1.json")

st.title("Ask AgentQ (Live LLM: qwen2.5-coder:7b)")
base_url = get_agentq_url()


@st.cache_data
def _load_tasks() -> list[dict[str, Any]]:
    data = yaml.safe_load(TASKS_PATH.read_text(encoding="utf-8"))
    return list(data.get("tasks", []))


@st.cache_data
def _load_gt_sf01() -> dict[str, Any]:
    if not GT_SF01_PATH.exists():
        return {}
    return dict(json.loads(GT_SF01_PATH.read_text(encoding="utf-8")).get("tasks", {}))


tasks = _load_tasks()
gt_tasks = _load_gt_sf01()

input_mode = st.radio(
    "Question source",
    ["Pick a benchmark task (tasks.yaml)", "Type a custom question"],
    horizontal=True,
)

selected_task: dict[str, Any] | None = None
if input_mode == "Pick a benchmark task (tasks.yaml)":
    task_labels = [f"{t['id']} — {t['question']}" for t in tasks]
    chosen = st.selectbox("Task", options=task_labels)
    idx = task_labels.index(chosen)
    selected_task = tasks[idx]
    question = selected_task["question"]
    task_id = selected_task["id"]
else:
    question = st.text_input(
        "Ask an analytical question over TPC-H (SF 0.1)",
        value="How many orders are in each o_orderstatus?",
    )
    task_id = "custom-ui"

if st.button("Ask AgentQ", type="primary"):
    api_ok, api_err = check_api_health(base_url)
    if not api_ok:
        st.error(
            f"AgentQ API is not reachable at `{base_url}` ({api_err}).\n\n"
            "Start it in another terminal with:\n```bash\nmake serve\n```"
        )
        st.stop()

    try:
        check_ollama_ready(model="qwen2.5-coder:7b")
    except RuntimeError as exc:
        st.error(
            f"{exc}\n\n"
            "Make sure Ollama is running (`ollama serve`) and `qwen2.5-coder:7b` is pulled "
            "(`ollama pull qwen2.5-coder:7b`)."
        )
        st.stop()

    try:
        httpx.post(f"{base_url}/cache/invalidate", json={}, timeout=10.0).raise_for_status()
    except Exception as exc:
        st.error(f"Failed to clear cache at `{base_url}`: {exc}")
        st.stop()

    backend = AgentQBackend(base_url=base_url)
    steps_container = st.container()
    db_time_ms_acc: list[float] = []

    def _on_step(ev: dict[str, Any]) -> None:
        db_time_ms_acc.append(float(ev["elapsed_ms"]))
        with steps_container:
            with st.container(border=True):
                st.markdown(
                    f"**Step {ev['step']}** &nbsp; {route_badge(ev['route'])} &nbsp; "
                    f"{label_badge(ev['label'])} &nbsp; Status: `{ev['status']}`"
                )
                if ev.get("sql"):
                    st.code(pretty_sql(ev["sql"]), language="sql")
                c1, c2, c3 = st.columns(3)
                c1.metric("Time (ms)", f"{ev['elapsed_ms']:,.2f}")
                c2.metric("DB Queries", ev["db_queries"])
                c3.metric("Estimated Rows Scanned", f"{ev['estimated_rows_scanned']:,}")
                c3.caption("estimated from the query plan")
                if ev.get("ci_95"):
                    with st.expander("95% CI", expanded=False):
                        st.json(ev["ci_95"])
                if ev.get("hints"):
                    for h in ev["hints"]:
                        msg = f"**{h.get('kind', 'hint')}**: {h.get('message', '')}"
                        if h.get("suggestion"):
                            msg += f" — *Suggestion:* `{h['suggestion']}`"
                        st.info(msg)

    with st.spinner("Running qwen2.5-coder:7b against AgentQ..."):
        res = run_llm_task(
            task_id=task_id,
            question=question,
            backend=backend,
            provider="ollama",
            model="qwen2.5-coder:7b",
            on_step=_on_step,
        )

    st.divider()
    st.subheader("Final Answer")
    db_time_s = sum(db_time_ms_acc) / 1000.0
    llm_time_s = max(0.0, res.elapsed_s - db_time_s)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("DB Time (s)", f"{db_time_s:,.2f}")
    m2.metric("LLM Time (s)", f"{llm_time_s:,.2f}")
    m3.metric("DB Queries", f"{res.db_queries:,}")
    m4.metric("Turns", f"{res.steps:,}")
    m5.metric("Tokens", f"{res.tokens_used:,}")
    st.caption(f"Total elapsed time: {res.elapsed_s:,.2f} s")

    if res.final_answer and isinstance(res.final_answer, dict) and "rows" in res.final_answer:
        cols = res.final_answer.get("columns")
        df_ans = (
            pd.DataFrame(res.final_answer["rows"], columns=cols)
            if cols and len(res.final_answer["rows"]) > 0
            else pd.DataFrame(res.final_answer["rows"])
        )
        st.dataframe(format_dataframe_numbers(df_ans), use_container_width=True, hide_index=True)
        if res.final_answer.get("summary"):
            st.write(res.final_answer["summary"])
    elif res.final_rows:
        st.dataframe(
            format_dataframe_numbers(pd.DataFrame(res.final_rows)),
            use_container_width=True,
            hide_index=True,
        )
    elif res.final_answer:
        st.json(res.final_answer)

    if selected_task is not None and selected_task["id"] in gt_tasks:
        gt_rows = gt_tasks[selected_task["id"]]["rows"]
        ok = _rows_match(res.final_rows, gt_rows, selected_task.get("comparison", "exact"))
        if ok:
            st.success("Answer matches SF 0.1 ground truth!")
        else:
            st.error("Answer does not match SF 0.1 ground truth.")
            with st.expander("Expected ground-truth rows"):
                st.dataframe(
                    format_dataframe_numbers(pd.DataFrame(gt_rows)),
                    use_container_width=True,
                    hide_index=True,
                )
