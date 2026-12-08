"""Shared helpers for the AgentQ Streamlit demo UI."""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
import pandas as pd
import sqlglot
import streamlit as st

_HASH_SUFFIX_RE = re.compile(r"\s*\((?:cached under\s+)?[0-9a-f]{12,}\)", re.IGNORECASE)


def get_agentq_url() -> str:
    """Return AgentQ API base URL from AGENTQ_URL env var or default localhost:8000."""
    return os.environ.get("AGENTQ_URL", "http://127.0.0.1:8000").rstrip("/")


def check_api_health(base_url: str) -> tuple[bool, dict[str, Any] | str]:
    """Return (True, health_json) if AgentQ API is reachable, else (False, error_msg)."""
    try:
        resp = httpx.get(f"{base_url}/health", timeout=3.0)
        resp.raise_for_status()
        return True, resp.json()
    except Exception as exc:
        return False, str(exc)


def render_api_status_sidebar(base_url: str) -> bool:
    """Render API connection status in the sidebar and return whether API is up."""
    ok, info = check_api_health(base_url)
    with st.sidebar:
        st.caption(f"API URL: `{base_url}`")
        if ok and isinstance(info, dict):
            st.success(
                f"API online ({info.get('db_backend')}, {info.get('tables')} tables)"
            )
            return True
        st.error(
            f"AgentQ API is not reachable at `{base_url}`.\n\n"
            "Start it in another terminal with:\n```bash\nmake serve\n```"
        )
        return False


def route_badge(route: str) -> str:
    colors = {
        "cache": "green",
        "partial-cache": "blue",
        "sample": "orange",
        "exact": "violet",
        "sandbox": "red",
        "schema": "gray",
    }
    color = colors.get(route, "gray")
    return f":{color}-badge[{route}]"


def label_badge(label: str) -> str:
    return f":gray-badge[{label}]"


def clean_planner_note(note: str | None) -> str:
    """Remove internal hex query/fragment hashes from planner notes."""
    if not note:
        return ""
    return _HASH_SUFFIX_RE.sub("", note).strip()


def format_number(val: Any) -> Any:
    """Format int/float with thousands separators and 2 decimal places."""
    if isinstance(val, bool):
        return val
    if isinstance(val, int):
        return f"{val:,}"
    if isinstance(val, float):
        return f"{val:,.2f}"
    return val


def format_dataframe_numbers(df: pd.DataFrame) -> pd.DataFrame:
    """Return a display copy of df with numeric values formatted."""
    out = df.copy()
    for col in out.columns:
        if pd.api.types.is_numeric_dtype(out[col]):
            out[col] = out[col].apply(
                lambda v: "" if pd.isna(v) else format_number(v)
            )
    return out


def pretty_sql(sql: str) -> str:
    """Pretty-print SQL with sqlglot so it wraps cleanly across lines."""
    stripped = sql.strip()
    if not stripped or stripped.startswith("--"):
        return stripped
    try:
        parts = sqlglot.transpile(stripped, read="sqlite", write="sqlite", pretty=True)
        return parts[0] if parts else stripped
    except Exception:
        return stripped
