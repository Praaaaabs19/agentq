"""Shared helpers for the AgentQ Streamlit demo UI."""

from __future__ import annotations

import os
from typing import Any

import httpx
import streamlit as st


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
