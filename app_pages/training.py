"""今日训练：确定性每日三项计划与完成状态。"""

from datetime import date

import streamlit as st

from algolens.cf_client import (
    GLOBAL_CODEFORCES_RATE_LIMITER,
    CodeforcesClient,
    CodeforcesClientError,
)
from algolens.dashboard_service import DashboardServiceError
from algolens.problemset_cache import ProblemsetCacheError, ProblemsetCacheService
from ui_common import (
    get_dashboard_service,
    get_settings,
    render_actionable_error,
    render_empty_state,
)

TASK_TYPE_LABELS = {
    "upsolve": "待补题",
    "weak_tag": "薄弱标签",
    "stretch": "挑战题",
    "review": "间隔复习",
}
TASK_TYPE_COLORS = {
    "upsolve": "red",
    "weak_tag": "orange",
    "stretch": "blue",
    "review": "violet",
}
PLAN_STATUS_BADGES = {
    "pending": ("待开始", "orange"),
    "started": ("进行中", "blue"),
    "completed": ("已完成", "green"),
    "skipped": ("已跳过", "gray"),
}


def _update_plan_status(item_id: int, status: str) -> bool:
    """Update one task status and render a recoverable error on failure."""
    try:
        service.update_daily_plan_status(item_id, status)
    except DashboardServiceError as exc:
        render_actionable_error(
            str(exc),
            next_step="保留当前页面，检查本地数据库后再次点击该操作。",
            title="训练状态未更新",
        )
        return False
    return True


settings = get_settings()
service = get_dashboard_service()

today = date.today()
st.subheader(f"今日训练 · {today.isoformat()}")

notice = st.session_state.pop("training_notice", None)
if isinstance(notice, str):
    st.success(notice, icon=":material/check_circle:")
notices = st.session_state.pop("training_notices", ())
if isinstance(notices, tuple):
    for item in notices:
        if isinstance(item, str):
            st.info(item, icon=":material/info:")

try:
    snapshot = service.load_snapshot(today)
except DashboardServiceError as exc:
    render_actionable_error(
        str(exc),
        next_step="按提示检查本地数据库后刷新页面；必要时重新同步 Handle。",
        title="训练计划读取失败",
    )
    st.stop()

if snapshot is None:
    render_empty_state(
        "还没有可用于生成训练计划的 Codeforces 数据。",
        next_step="在侧边栏输入 Handle，并点击“同步最近提交”。",
        title="尚未同步 Handle",
    )
    st.stop()

if st.button("生成或刷新今日训练", type="primary", icon=":material/auto_awesome:"):
    with st.spinner(
        "正在读取题库缓存并生成今日训练……",
        show_time=True,
    ):
        try:
            with CodeforcesClient(
                str(settings.codeforces_api_base_url),
                rate_limiter=GLOBAL_CODEFORCES_RATE_LIMITER,
            ) as client:
                cache_result = ProblemsetCacheService(
                    settings.database_path, client
                ).get_problemset()
            plan = service.generate_daily_plan(today, cache_result.problemset)
        except (
            CodeforcesClientError,
            ProblemsetCacheError,
            DashboardServiceError,
        ) as exc:
            render_actionable_error(
                str(exc),
                next_step="检查网络或本地缓存权限，然后再次点击生成按钮。",
                title="训练计划生成失败",
            )
        else:
            source = "本地题库缓存" if cache_result.from_cache else "Codeforces 最新题库"
            st.session_state["training_notice"] = (
                f"已生成 {len(plan.items)} 项训练，题库来源：{source}。"
            )
            st.session_state["training_notices"] = plan.notices
            st.rerun()

if not snapshot.daily_plan_items:
    render_empty_state(
        "今天还没有训练计划。",
        next_step="点击上方“生成或刷新今日训练”。",
        title="暂无今日任务",
    )
    st.stop()

for item in snapshot.daily_plan_items:
    with st.container(border=True):
        type_label = TASK_TYPE_LABELS.get(item.task_type, item.task_type)
        type_color = TASK_TYPE_COLORS.get(item.task_type, "gray")
        problem_label = (
            f"{item.problem.contest_id}{item.problem.problem_index} · {item.problem.name}"
            if item.problem is not None
            else "题目已不可用"
        )
        st.markdown(f":{type_color}-badge[{type_label}] **{problem_label}**")
        if item.problem is None:
            st.warning(
                "该训练项关联的题目已不可用。"
                "\n\n**下一步：** 点击页面上方按钮重新生成今日训练。",
                title="无法打开题目",
                icon=":material/warning:",
            )
        st.write(item.reason)
        requested_status: str | None = None
        with st.container(horizontal=True):
            if item.codeforces_url is not None:
                st.link_button(
                    "打开 Codeforces",
                    item.codeforces_url,
                    key=f"open_cf_{item.id}",
                    icon=":material/open_in_new:",
                )
            if item.status == "pending":
                if st.button(
                    "完成",
                    key=f"complete_plan_{item.id}",
                    icon=":material/check:",
                ):
                    requested_status = "completed"
                if st.button(
                    "跳过",
                    key=f"skip_plan_{item.id}",
                    icon=":material/skip_next:",
                ):
                    requested_status = "skipped"
        if requested_status is not None and _update_plan_status(
            item.id,
            requested_status,
        ):
            action_label = "完成" if requested_status == "completed" else "跳过"
            st.session_state["training_notice"] = (
                f"训练任务已标记为{action_label}。"
            )
            st.rerun()
        if item.status != "pending":
            status_label, status_color = PLAN_STATUS_BADGES.get(
                item.status, (item.status, "gray")
            )
            st.markdown(f":{status_color}-badge[{status_label}]")
