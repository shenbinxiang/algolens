"""AlgoLens entry point: configuration, navigation, and the sidebar sync panel.

Business rules remain in ``src/algolens`` services; page composition lives in
``app_pages/`` and shared page helpers in ``ui_common.py``.
"""

import sys
from pathlib import Path

import streamlit as st

# Keep the documented ``streamlit run app.py`` command working with the src layout.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from pydantic import ValidationError

from algolens.cf_client import (
    GLOBAL_CODEFORCES_RATE_LIMITER,
    CodeforcesClient,
    CodeforcesClientError,
)
from algolens.config import Settings, load_settings
from algolens.database import (
    DatabaseError,
    has_registered_users,
    initialize_database,
)
from algolens.credential_service import CredentialServiceError
from algolens.user_context import UserContextError, current_user_from_headers
from algolens.sync_service import SubmissionSyncError, SubmissionSyncService
from ui_common import (
    CURRENT_USER_SESSION_KEY,
    SETTINGS_SESSION_KEY,
    get_credential_service,
    render_actionable_error,
)


def render_sidebar_sync(settings: Settings) -> None:
    """Render the global Codeforces sync controls and feedback in the sidebar."""
    with st.sidebar:
        st.markdown("**同步 Codeforces 提交**")
        current_user = st.session_state.get(CURRENT_USER_SESSION_KEY)
        multi_user = current_user is not None
        if multi_user or settings.codeforces_auth_enabled:
            st.markdown(
                ":green-badge[本人认证] 将获取最近 1000 条提交及可用源码，"
                "源码只保存在本机。"
            )
        else:
            st.markdown(
                ":gray-badge[匿名同步] 只获取最近 1000 条公开提交元数据；"
                "配置本人的 CF API Key/Secret 后可同步源码。"
            )
        if multi_user:
            handle = current_user.username
            st.text_input(
                "Codeforces Handle",
                value=handle,
                disabled=True,
                key="cf_handle_authenticated",
            )
        else:
            handle = st.text_input(
                "Codeforces Handle",
                key="cf_handle",
                placeholder="例如：tourist",
            )

        if not st.button(
            "同步最近提交",
            type="primary",
            icon=":material/sync:",
        ):
            return

        with st.spinner(
            "正在从 Codeforces 获取并保存提交记录……",
            show_time=True,
        ):
            try:
                if multi_user:
                    credentials = get_credential_service().decrypt_for_user(
                        current_user.user_id
                    )
                    api_key = credentials.cf_api_key
                    api_secret = credentials.cf_api_secret
                else:
                    api_key = (
                        settings.codeforces_api_key.get_secret_value()
                        if settings.codeforces_api_key is not None
                        else None
                    )
                    api_secret = (
                        settings.codeforces_api_secret.get_secret_value()
                        if settings.codeforces_api_secret is not None
                        else None
                    )
                with CodeforcesClient(
                    str(settings.codeforces_api_base_url),
                    api_key=api_key,
                    api_secret=api_secret,
                    rate_limiter=GLOBAL_CODEFORCES_RATE_LIMITER,
                ) as client:
                    result = SubmissionSyncService(
                        settings.database_path,
                        client,
                        user_id=(
                            current_user.user_id if multi_user else None
                        ),
                    ).sync_handle(handle)
            except (
                CodeforcesClientError,
                CredentialServiceError,
                SubmissionSyncError,
            ) as exc:
                render_actionable_error(
                    str(exc),
                    next_step=(
                        "按提示检查 Handle、网络或本地配置，"
                        "然后再次点击“同步最近提交”。"
                    ),
                    title="同步未完成",
                )
                return

        if result.fetched_submissions == 0:
            st.success(
                f"已验证 Handle“{result.handle}”，但暂未找到公开提交记录。"
                "完成一次提交后可以再次同步。"
            )
        elif result.inserted_submissions == 0:
            st.success(
                f"同步完成：已检查 {result.fetched_submissions} 条提交，"
                "没有发现新的记录。"
            )
        else:
            st.success(
                f"同步完成：已获取 {result.fetched_submissions} 条提交，"
                f"新增保存 {result.inserted_submissions} 条。"
            )
        if multi_user or settings.codeforces_auth_enabled:
            st.info(
                f"本次已确认并保存 {result.source_submissions} 条本人源码；"
                "可在题目复盘中选择提交进行预填。"
            )
        st.info("提交记录已保存在本机。下一步可在数据看板查看训练统计。")


def main() -> None:
    """Load validated settings, then render navigation, sidebar, and the page."""
    st.set_page_config(
        page_title="AlgoLens",
        page_icon=":material/insights:",
        layout="wide",
    )
    try:
        settings = load_settings()
    except ValidationError:
        render_actionable_error(
            "配置无效：URL、模型名、数据库路径、"
            "CF 凭据组合或 APP_ENV 不符合要求。",
            next_step="修改本地 .env 后刷新页面。",
            title="应用无法启动",
        )
        st.stop()

    current_user = None
    if settings.multi_user_enabled:
        try:
            current_user = current_user_from_headers(st.context.headers)
        except UserContextError:
            render_actionable_error(
                "登录上下文无效，不能进入多用户数据页面。",
                next_step="请从 /auth/login 重新登录。",
                title="需要登录",
            )
            st.stop()

    try:
        initialize_database(settings.database_path)
    except DatabaseError:
        render_actionable_error(
            "无法初始化本地数据库。",
            next_step=(
                "检查 DATABASE_PATH 指向的目录是否存在且可写，"
                "然后刷新页面。"
            ),
            title="应用无法启动",
        )
        st.stop()
    if (
        settings.app_env == "production"
        and not settings.multi_user_enabled
        and has_registered_users(settings.database_path)
    ):
        render_actionable_error(
            "生产数据库已经包含多用户账号，不能使用单用户入口。",
            next_step="配置 AUTH_MASTER_KEY 并通过 asgi_app.py 启动。",
            title="已拒绝不安全启动",
        )
        st.stop()

    safe_settings = settings.model_copy(
        update={
            "auth_master_key": None,
            "deepseek_api_key": None if settings.multi_user_enabled else settings.deepseek_api_key,
            "codeforces_api_key": None if settings.multi_user_enabled else settings.codeforces_api_key,
            "codeforces_api_secret": None if settings.multi_user_enabled else settings.codeforces_api_secret,
        }
    )
    st.session_state[SETTINGS_SESSION_KEY] = safe_settings
    if current_user is not None:
        st.session_state[CURRENT_USER_SESSION_KEY] = current_user

    pages = [
            st.Page(
                "app_pages/dashboard.py",
                title="数据看板",
                icon=":material/dashboard:",
                default=True,
            ),
            st.Page(
                "app_pages/review.py",
                title="题目复盘",
                icon=":material/chat:",
            ),
            st.Page(
                "app_pages/error_profile.py",
                title="错误画像",
                icon=":material/psychology:",
            ),
            st.Page(
                "app_pages/training.py",
                title="今日训练",
                icon=":material/task_alt:",
            ),
        ]
    if current_user is not None:
        pages.append(
            st.Page(
                "app_pages/account.py",
                title="账号设置",
                icon=":material/manage_accounts:",
            )
        )
    page = st.navigation(pages)
    render_sidebar_sync(safe_settings)
    page.run()


if __name__ == "__main__":
    main()
