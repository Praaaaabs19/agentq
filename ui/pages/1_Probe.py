"""Probe page: send raw SQL probes directly to AgentQ without an LLM."""

from __future__ import annotations

from typing import Any

import httpx
import pandas as pd
import streamlit as st

from ui.common import (
    clean_planner_note,
    format_number,
    get_agentq_url,
    label_badge,
    route_badge,
)

EXAMPLES: dict[str, dict[str, Any]] = {
    "Repeat a query (cache)": {
        "sql": (
            "SELECT l_shipmode, SUM(l_extendedprice * (1 - l_discount)) AS revenue "
            "FROM lineitem GROUP BY l_shipmode ORDER BY revenue DESC"
        ),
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


def _clear_probe_outputs() -> None:
    for key in (
        "probe_last_resp",
        "probe_explain",
        "probe_real_check",
    ):
        st.session_state[key] = None


def _run_probe(
    base_url: str,
    sql: str,
    mode: str,
    session_id: str,
    what_if_text: str = "",
    auto_fix: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "sql": sql,
        "mode": mode,
        "session_id": session_id,
        "options": {"auto_fix": auto_fix},
    }
    if mode == "what-if":
        stmts = [line.strip() for line in what_if_text.splitlines() if line.strip()]
        payload["what_if"] = {"statements": stmts}
    r = httpx.post(f"{base_url}/probe", json=payload, timeout=60.0)
    r.raise_for_status()
    return dict(r.json())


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
if "probe_explain" not in st.session_state:
    st.session_state["probe_explain"] = None
if "probe_real_check" not in st.session_state:
    st.session_state["probe_real_check"] = None
if "probe_first_runs" not in st.session_state:
    st.session_state["probe_first_runs"] = {}

st.caption("Load an example probe:")
ex_cols = st.columns(4)
for idx, (ex_name, ex_cfg) in enumerate(EXAMPLES.items()):
    if ex_cols[idx].button(ex_name, use_container_width=True):
        st.session_state["probe_sql"] = ex_cfg["sql"]
        st.session_state["probe_mode"] = ex_cfg["mode"]
        st.session_state["probe_whatif"] = ex_cfg["what_if"]
        _clear_probe_outputs()
        st.rerun()

col_left, col_right = st.columns([2, 1])
with col_left:
    sql_input = st.text_area(
        "SQL Query", key="probe_sql", height=130, on_change=_clear_probe_outputs
    )
with col_right:
    mode_input = st.selectbox(
        "Mode",
        options=["explore", "exact", "what-if"],
        key="probe_mode",
        on_change=_clear_probe_outputs,
    )
    session_id = st.text_input("Session ID", value="ui-probe", on_change=_clear_probe_outputs)

what_if_text = ""
if mode_input == "what-if":
    what_if_text = st.text_area(
        "What-if Statements (one per line)",
        key="probe_whatif",
        height=90,
        on_change=_clear_probe_outputs,
    )

btn_col1, btn_col2, _ = st.columns([1, 1, 4])
run_clicked = btn_col1.button("Run", type="primary", use_container_width=True)
clear_clicked = btn_col2.button("Clear cache", use_container_width=True)

if clear_clicked:
    try:
        inv_resp = httpx.post(f"{base_url}/cache/invalidate", json={}, timeout=10.0)
        inv_resp.raise_for_status()
        inv_data = inv_resp.json()
        st.session_state["probe_first_runs"] = {}
        st.success(f"Cache cleared ({inv_data.get('invalidated', 0)} entries invalidated).")
    except Exception as exc:
        st.error(
            f"Could not reach AgentQ API at `{base_url}` ({exc}). "
            "Start it with `make serve`."
        )

if run_clicked:
    _clear_probe_outputs()
    try:
        data = _run_probe(base_url, sql_input, mode_input, session_id, what_if_text)
        st.session_state["probe_last_resp"] = data

        # Track first-run vs cache-hit comparison stats
        run_key = f"{mode_input}::{sql_input.strip()}"
        cost = data.get("cost") or {}
        if data.get("status") == "ok" and data.get("route") not in (
            "cache",
            "partial-cache",
            "schema",
        ):
            st.session_state["probe_first_runs"][run_key] = {
                "elapsed_ms": float(cost.get("elapsed_ms", 0.0)),
                "db_queries": int(cost.get("db_queries", 0)),
            }

        # For explore mode, also fetch /explain full-table estimate
        if mode_input == "explore" and sql_input.strip():
            ex_r = httpx.post(
                f"{base_url}/explain", json={"sql": sql_input}, timeout=10.0
            )
            if ex_r.status_code == 200:
                st.session_state["probe_explain"] = ex_r.json()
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
        f"**Label:** {label_badge(label)}"
    )
    note = clean_planner_note(resp.get("planner_note"))
    if note:
        st.info(note)

    cost = resp.get("cost") or {}
    is_cache_hit = route in ("cache", "partial-cache", "schema")
    rows_scanned_val = int(cost.get("actual_rows_scanned", 0))

    m1, m2, m3 = st.columns(3)
    m1.metric("Elapsed (ms)", f"{cost.get('elapsed_ms', 0.0):,.2f}")
    m2.metric("DB Queries", int(cost.get("db_queries", 0)))
    if is_cache_hit:
        m3.metric("Estimated Rows Scanned", "0 (served from cache)")
    else:
        m3.metric("Estimated Rows Scanned", f"{rows_scanned_val:,}")

    # First-run -> Repeat comparison banner on cache hit
    if route == "cache":
        run_key = f"{mode_input}::{sql_input.strip()}"
        first_stats = st.session_state.get("probe_first_runs", {}).get(run_key)
        if first_stats:
            st.success(
                f"First run: {first_stats['elapsed_ms']:,.2f} ms, "
                f"{first_stats['db_queries']} DB queries → "
                f"Repeat: {cost.get('elapsed_ms', 0.0):,.2f} ms, 0 DB queries"
            )

    # Explore /explain comparison banner
    explain_data = st.session_state.get("probe_explain")
    if explain_data and route == "sample":
        est_exact = int(explain_data.get("estimated_rows_scanned", 0))
        if est_exact > 0:
            pct_fewer = max(0.0, (est_exact - rows_scanned_val) / est_exact * 100.0)
            st.info(
                f"Exact would scan ~{est_exact:,} rows; "
                f"the sample scanned {rows_scanned_val:,} ({pct_fewer:.1f}% fewer)"
            )

    # Results table (with inline 95% CIs for approximate results)
    result = resp.get("result") or {}
    approx = resp.get("approximation")
    if result.get("columns"):
        cols = list(result["columns"])
        raw_rows = list(result.get("rows", []))
        ci_95 = (approx or {}).get("ci_95") or {}

        display_rows: list[list[Any]] = []
        for r_idx, row in enumerate(raw_rows):
            out_row: list[Any] = []
            for c_idx, val in enumerate(row):
                col_name = cols[c_idx]
                if col_name in ci_95 and r_idx < len(ci_95[col_name]):
                    bounds = ci_95[col_name][r_idx]
                    out_row.append(
                        f"{format_number(val)} "
                        f"({format_number(bounds['low'])} – {format_number(bounds['high'])})"
                    )
                else:
                    out_row.append(format_number(val))
            display_rows.append(out_row)

        df_res = pd.DataFrame(display_rows, columns=cols)
        st.dataframe(df_res, use_container_width=True, hide_index=True)

        if approx and approx.get("low_confidence_groups"):
            st.warning(
                "Low-confidence groups (< 30 sampled rows): "
                + ", ".join(approx["low_confidence_groups"])
            )
    elif status == "ok":
        st.write("Query returned 0 columns.")

    # What-if "Check real data" side-by-side comparison
    if mode_input == "what-if" and status == "ok":
        if st.button("Check real data"):
            try:
                real_resp = _run_probe(base_url, sql_input, "exact", session_id)
                st.session_state["probe_real_check"] = real_resp
            except Exception as exc:
                st.error(f"Could not query real database: {exc}")

        real_resp = st.session_state.get("probe_real_check")
        if real_resp is not None and real_resp.get("status") == "ok":
            sb_rows = result.get("rows", [])
            rl_rows = (real_resp.get("result") or {}).get("rows", [])
            sb_val = (
                format_number(sb_rows[0][0])
                if len(sb_rows) == 1 and len(sb_rows[0]) == 1
                else f"{len(sb_rows)} row(s)"
            )
            rl_val = (
                format_number(rl_rows[0][0])
                if len(rl_rows) == 1 and len(rl_rows[0]) == 1
                else f"{len(rl_rows)} row(s)"
            )
            st.success(f"In sandbox: **{sb_val}** → Real database: **{rl_val}**")

    # Hints + Apply suggestion (via API auto_fix)
    hints = resp.get("hints") or []
    if hints:
        st.subheader("Hints")
        has_dym = False
        for h in hints:
            msg = f"**{h.get('kind', 'hint')}**: {h.get('message', '')}"
            if h.get("suggestion"):
                msg += f" — *Suggestion:* `{h['suggestion']}`"
            if h.get("kind") == "did_you_mean" and h.get("suggestion"):
                has_dym = True
            if status == "error":
                st.error(msg)
            else:
                st.warning(msg)

        if has_dym and status == "error":
            if st.button("Apply suggestion", type="secondary"):
                try:
                    fixed_resp = _run_probe(
                        base_url,
                        sql_input,
                        mode_input,
                        session_id,
                        what_if_text,
                        auto_fix=True,
                    )
                    for h in fixed_resp.get("hints") or []:
                        if h.get("kind") == "auto_fixed" and h.get("suggestion"):
                            st.session_state["probe_sql"] = h["suggestion"]
                    st.session_state["probe_last_resp"] = fixed_resp
                    st.rerun()
                except Exception as exc:
                    st.error(f"Auto-fix failed: {exc}")

    with st.expander("Raw response", expanded=False):
        st.json(resp)

with st.expander(f"Session Metrics (`{session_id}`)", expanded=False):
    try:
        mr = httpx.get(f"{base_url}/metrics/{session_id}", timeout=5.0)
        mr.raise_for_status()
        mdata = mr.json()
        s1, s2, s3, s4 = st.columns(4)
        s1.metric("Probes", int(mdata.get("total_probes", 0)))
        s2.metric("DB Queries", int(mdata.get("total_db_queries", 0)))
        s3.metric("Estimated Rows Scanned", f"{int(mdata.get('total_rows_scanned', 0)):,}")
        s4.metric("Cache Hit Rate", f"{float(mdata.get('cache_hit_rate', 0.0)) * 100:.2f}%")
        routes_dict = mdata.get("routes") or {}
        if routes_dict:
            df_routes = pd.DataFrame(
                [{"Route": k, "Count": f"{v:,}"} for k, v in routes_dict.items()]
            )
            st.dataframe(df_routes, use_container_width=True, hide_index=True)
    except Exception as exc:
        st.info(f"Session metrics unavailable ({exc}).")
