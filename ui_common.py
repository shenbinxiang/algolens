"""Shared helpers for AlgoLens Streamlit pages.

Pages under ``app_pages/`` are direct scripts; cross-page helpers live here so
page files stay focused on layout. Business rules remain in ``src/algolens``.
"""

import sys
from pathlib import Path

# Keep ``algolens`` imports working when pages run via ``streamlit run app.py``.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import streamlit as st
from pydantic import SecretStr

from algolens.config import Settings, load_settings
from algolens.credential_service import CredentialService
from algolens.dashboard_service import DashboardService
from algolens.models import CurrentUser
from algolens.user_context import current_user_from_headers

SETTINGS_SESSION_KEY = "algolens_settings"
CURRENT_USER_SESSION_KEY = "algolens_current_user"


def get_settings() -> Settings:
    """Return the validated settings stored by the app entry point."""
    return st.session_state[SETTINGS_SESSION_KEY]


def get_dashboard_service() -> DashboardService:
    """Build the dashboard service for the current app settings."""
    settings = get_settings()
    current_user = get_current_user()
    return DashboardService(
        settings.database_path,
        profile_id=current_user.profile_id if current_user is not None else None,
    )


def get_current_user() -> CurrentUser | None:
    """Return the ASGI-verified owner, or ``None`` in legacy single-user mode."""
    value = st.session_state.get(CURRENT_USER_SESSION_KEY)
    if isinstance(value, CurrentUser):
        return value
    settings = get_settings()
    if not settings.multi_user_enabled:
        return None
    current_user = current_user_from_headers(st.context.headers)
    st.session_state[CURRENT_USER_SESSION_KEY] = current_user
    return current_user


def get_credential_service() -> CredentialService:
    """Build a server-key credential service without caching plaintext."""
    return CredentialService.from_settings(load_settings())


def get_deepseek_settings() -> Settings:
    """Return transient settings containing only the current user's DeepSeek key."""
    settings = get_settings()
    current_user = get_current_user()
    if current_user is None:
        return settings
    credentials = get_credential_service().decrypt_for_user(
        current_user.user_id
    )
    return settings.model_copy(
        update={"deepseek_api_key": SecretStr(credentials.deepseek_api_key)}
    )


def is_deepseek_configured() -> bool:
    """Return a safe availability flag without decrypting the user's key."""
    current_user = get_current_user()
    if current_user is None:
        return get_settings().deepseek_enabled
    status = get_credential_service().get_status(current_user.user_id)
    return status is not None and status.deepseek_configured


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
