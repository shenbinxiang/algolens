"""Shared helpers for AlgoLens Streamlit pages.

Pages under ``app_pages/`` are direct scripts; cross-page helpers live here so
page files stay focused on layout. Business rules remain in ``src/algolens``.
"""

import sys
from pathlib import Path

# Keep ``algolens`` imports working when pages run via ``streamlit run app.py``.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import streamlit as st

from algolens.config import Settings
from algolens.dashboard_service import DashboardService

SETTINGS_SESSION_KEY = "algolens_settings"


def get_settings() -> Settings:
    """Return the validated settings stored by the app entry point."""
    return st.session_state[SETTINGS_SESSION_KEY]


def get_dashboard_service() -> DashboardService:
    """Build the dashboard service for the current app settings."""
    return DashboardService(get_settings().database_path)


def render_actionable_error(
    message: str,
    *,
    next_step: str,
    title: str = "操作未完成",
) -> None:
    """Show a blocking error together with one concrete recovery action."""
    st.error(
        f"{message}\n\n**下一步：** {next_step}",
        title=title,
        icon=":material/error:",
    )


def render_empty_state(
    message: str,
    *,
    next_step: str,
    title: str = "暂时没有内容",
) -> None:
    """Show why a page is empty and how the user can continue."""
    st.info(
        f"{message}\n\n**下一步：** {next_step}",
        title=title,
        icon=":material/inbox:",
    )
