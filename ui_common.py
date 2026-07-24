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
