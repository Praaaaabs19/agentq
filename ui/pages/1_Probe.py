"""Probe page: send raw SQL probes directly to AgentQ without an LLM."""

from __future__ import annotations

from typing import Any

import httpx
import pandas as pd
import streamlit as st

from ui.common import get_agentq_url, label_badge, route_badge

EXAMPLES: dict[str, dict[str, Any]] = {
    "Repeat a query (cache)": {
        "sql": "SELECT n_nationkey, n_name FROM nation WHERE n_regionkey = 1 ORDER BY n_nationkey",
        "mode": "exact",
        "what_if": "",
    },
    "Explore with a sample (CI)": {
        "sql": (
            "SELECT l_returnflag, COUNT(*) AS cnt, AVG(l_quantity) AS avg_qty "
            "FROM lineitem GROUP BY l_returnflag ORDER BY l_returnflag"
        ),
        "mode": "explore",
        "what_if": "",
    },
    "What-if delete (sandbox)": {
        "sql": "SELECT COUNT(*) AS remaining_nations FROM nation",
        "mode": "what-if",
        "what_if": "DELETE FROM nation WHERE n_regionkey = 0",
    },
    "Misspelt column (hint)": {
        "sql": "SELECT COUNT(*) FROM lineitem WHERE l_recieptdate >= '1995-01-01'",
        "mode": "exact",
        "what_if": "",
    },
}

st.title("Probe Gateway (No LLM)")
base_url = get_agentq_url()

if "probe_sql" not in st.session_state:
    st.session_state["probe_sql"] = EXAMPLES["Explore with a sample (CI)"]["sql"]
if "probe_mode" not in st.session_state:
    st.session_state["probe_mode"] = "explore"
if "probe_whatif" not in st.session_state:
    st.session_state["probe_whatif"] = ""
if "probe_last_resp" not in st.session_state:
    st.session_state["probe_last_resp"] = None

st.caption("Load an example probe:")
ex_cols = st.columns(4)
for idx, (ex_name, ex_cfg) in enumerate(EXAMPLES.items()):
    if ex_cols[idx].button(ex_name, use_container_width=True):
        st.session_state["probe_sql"] = ex_cfg["sql"]
        st.session_state["probe_mode"] = ex_cfg["mode"]
        st.session_state["probe_whatif"] = ex_cfg["what_if"]
        st.rerun()

col_left, col_right = st.columns([2, 1])
with col_left:
    sql_input = st.text_area("SQL Query", key="probe_sql", height=130)
with col_right:
    mode_input = st.selectbox(
        "Mode",
        options=["explore", "exact", "what-if"],
        key="probe_mode",
    )
    session_id = st.text_input("Session ID", value="ui-probe")

what_if_text = ""
if mode_input == "what-if":
    what_if_text = st.text_area(
        "What-if Statements (one per line)",
        key="probe_whatif",
        height=90,
    )

btn_col1, btn_col2, _ = st.columns([1, 1, 4])
run_clicked = btn_col1.button("Run", type="primary", use_container_width=True)
clear_clicked = btn_col2.button("Clear cache", use_container_width=True)

if clear_clicked:
    try:
        inv_resp = httpx.post(f"{base_url}/cache/invalidate", json={}, timeout=10.0)
        inv_resp.raise_for_status()
        inv_data = inv_resp.json()
        st.success(f"Cache cleared ({inv_data.get('invalidated', 0)} entries invalidated).")
    except Exception as exc:
        st.error(
            f"Could not reach AgentQ API at `{base_url}` ({exc}). "
            "Start it with `make serve`."
        )

if run_clicked:
    payload: dict[str, Any] = {
        "sql": sql_input,
        "mode": mode_input,
        "session_id": session_id,
    }
    if mode_input == "what-if":
        stmts = [line.strip() for line in what_if_text.splitlines() if line.strip()]
        payload["what_if"] = {"statements": stmts}
    try:
        r = httpx.post(f"{base_url}/probe", json=payload, timeout=60.0)
        r.raise_for_status()
        st.session_state["probe_last_resp"] = r.json()
    except Exception as exc:
        st.error(
            f"Could not reach AgentQ API at `{base_url}` ({exc}). "
            "Start it with `make serve`."
        )

resp = st.session_state.get("probe_last_resp")
if resp is not None:
    st.divider()
    status = resp.get("status", "unknown")
    route = resp.get("route", "unknown")
    label = resp.get("label", "unknown")

    st.markdown(
        f"**Status:** `{status}` &nbsp; **Route:** {route_badge(route)} &nbsp; "
        f"**Label:** {label_badge(label)}",
        unsafe_allow_html=False,
    )
    if resp.get("planner_note"):
        st.info(resp["planner_note"])

    cost = resp.get("cost") or {}
    m1, m2, m3 = st.columns(3)
    m1.metric("Elapsed (ms)", f"{cost.get('elapsed_ms', 0.0):.2f}")
    m2.metric("DB Queries", int(cost.get("db_queries", 0)))
    m3.metric("Estimated Rows Scanned", f"{int(cost.get('actual_rows_scanned', 0)):,}")

    result = resp.get("result") or {}
    if result.get("columns"):
        df_res = pd.DataFrame(result.get("rows", []), columns=result["columns"])
        st.dataframe(df_res, use_container_width=True)
    elif status == "ok":
        st.write("Query returned 0 columns.")

    approx = resp.get("approximation")
    if approx and approx.get("ci_95"):
        with st.expander("95% Confidence Intervals", expanded=True):
            st.caption(
                f"Sample rate: {approx.get('sample_rate', 0.05):.0%} | "
                f"Rows sampled: {approx.get('rows_sampled', 0):,}"
            )
            st.json(approx["ci_95"])
            if approx.get("low_confidence_groups"):
                st.warning(
                    "Low-confidence groups (< 30 sampled rows): "
                    + ", ".join(approx["low_confidence_groups"])
                )

    hints = resp.get("hints") or []
    if hints:
        st.subheader("Hints")
        for h in hints:
            msg = f"**{h.get('kind', 'hint')}**: {h.get('message', '')}"
            if h.get("suggestion"):
                msg += f" — *Suggestion:* `{h['suggestion']}`"
            if status == "error":
                st.error(msg)
            else:
                st.warning(msg)

with st.expander(f"Session Metrics (`{session_id}`)", expanded=False):
    try:
        mr = httpx.get(f"{base_url}/metrics/{session_id}", timeout=5.0)
        mr.raise_for_status()
        st.json(mr.json())
    except Exception as exc:
        st.info(f"Session metrics unavailable ({exc}).")
