"""Multipage Streamlit demo UI for AgentQ (Probe, Ask, Results)."""

from __future__ import annotations

import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ui.common import get_agentq_url, render_api_status_sidebar  # noqa: E402

st.set_page_config(page_title="AgentQ Demo", page_icon="⚡", layout="wide")

agentq_url = get_agentq_url()
render_api_status_sidebar(agentq_url)

pages = [
    st.Page("pages/1_Probe.py", title="Probe", icon="🔍"),
    st.Page("pages/2_Ask.py", title="Ask", icon="🤖"),
    st.Page("pages/3_Results.py", title="Results", icon="📊"),
]
nav = st.navigation(pages)
nav.run()
