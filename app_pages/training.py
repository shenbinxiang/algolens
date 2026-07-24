"""今日训练：确定性每日三项计划与完成状态。"""

from datetime import date

import streamlit as st

from algolens.cf_client import CodeforcesClient, CodeforcesClientError
from algolens.dashboard_service import DashboardServiceError
from algolens.problemset_cache import ProblemsetCacheError, ProblemsetCacheService
from ui_common import get_dashboard_service, get_settings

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

settings = get_settings()
service = get_dashboard_service()

today = date.today()
st.subheader(f"今日训练 · {today.isoformat()}")

try:
    snapshot = service.load_snapshot(today)
except DashboardServiceError as exc:
    st.error(str(exc))
    st.stop()

if snapshot is None:
    st.info("请先在侧边栏同步 Codeforces Handle。")
    st.stop()

if st.button("生成或刷新今日训练", type="primary", icon=":material/auto_awesome:"):
    with st.spinner("正在读取题库缓存并生成今日训练……"):
        try:
            with CodeforcesClient(str(settings.codeforces_api_base_url)) as client:
                cache_result = ProblemsetCacheService(
                    settings.database_path, client
                ).get_problemset()
            plan = service.generate_daily_plan(today, cache_result.problemset)
        except (
            CodeforcesClientError,
            ProblemsetCacheError,
            DashboardServiceError,
        ) as exc:
            st.error(str(exc))
        else:
            source = "本地题库缓存" if cache_result.from_cache else "Codeforces 最新题库"
            st.success(f"已生成 {len(plan.items)} 项训练，题库来源：{source}。")
            for notice in plan.notices:
                st.info(notice)
            st.rerun()

snapshot = service.load_snapshot(today)
if snapshot is None or not snapshot.daily_plan_items:
    st.info("还没有今日训练计划。点击上方按钮生成。")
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
        st.write(item.reason)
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
                    service.update_daily_plan_status(item.id, "completed")
                    st.rerun()
                if st.button(
                    "跳过",
                    key=f"skip_plan_{item.id}",
                    icon=":material/skip_next:",
                ):
                    service.update_daily_plan_status(item.id, "skipped")
                    st.rerun()
        if item.status != "pending":
            status_label, status_color = PLAN_STATUS_BADGES.get(
                item.status, (item.status, "gray")
            )
            st.markdown(f":{status_color}-badge[{status_label}]")
