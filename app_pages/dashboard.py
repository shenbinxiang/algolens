"""数据看板：客观提交统计与确定性训练发现。"""

from datetime import date

import streamlit as st

from algolens.dashboard_service import DashboardServiceError
from ui_common import (
    get_dashboard_service,
    render_actionable_error,
    render_empty_state,
)

st.subheader("数据看板")

service = get_dashboard_service()
try:
    snapshot = service.load_snapshot(date.today())
except DashboardServiceError as exc:
    render_actionable_error(
        str(exc),
        next_step="按提示检查本地数据库后刷新页面；必要时重新同步 Handle。",
        title="看板读取失败",
    )
    st.stop()

if snapshot is None:
    render_empty_state(
        "还没有可展示的 Codeforces 训练数据。",
        next_step="在侧边栏输入 Handle，并点击“同步最近提交”。",
        title="尚未同步 Handle",
    )
    st.stop()

st.subheader(f"{snapshot.profile.cf_handle} 的训练概览")
if snapshot.profile.last_synced_at is not None:
    st.caption(
        f"最近同步：{snapshot.profile.last_synced_at:%Y-%m-%d %H:%M UTC}；"
        "更新数据请使用侧边栏的同步按钮。"
    )

with st.container(horizontal=True):
    st.metric("当前 rating", snapshot.profile.current_rating or "暂无", border=True)
    st.metric("AC 题数", snapshot.statistics.solved_problem_count, border=True)
    st.metric("待补题", len(snapshot.training_focus.pending_problems), border=True)
    st.metric("薄弱标签", len(snapshot.training_focus.weak_tags), border=True)

left, right = st.columns(2)
with left:
    with st.container(border=True):
        st.subheader("近期提交")
        if snapshot.statistics.recent_submissions:
            st.dataframe(
                [
                    {
                        "题目": f"{item.contest_id}{item.problem_index}",
                        "名称": item.problem_name,
                        "结果": item.verdict or "未知",
                        "难度": (
                            str(item.rating)
                            if item.rating is not None
                            else "未标"
                        ),
                    }
                    for item in snapshot.statistics.recent_submissions
                ],
                hide_index=True,
            )
        else:
            render_empty_state(
                "当前 Handle 还没有可统计的提交记录。",
                next_step="完成 Codeforces 提交后，在侧边栏重新同步。",
                title="暂无提交",
            )
with right:
    with st.container(border=True):
        st.subheader("薄弱标签")
        if snapshot.training_focus.weak_tags:
            st.bar_chart(
                {
                    "标签": [
                        item.tag for item in snapshot.training_focus.weak_tags
                    ],
                    "解题率": [
                        item.solve_rate
                        for item in snapshot.training_focus.weak_tags
                    ],
                },
                x="标签",
                y="解题率",
            )
            st.dataframe(
                [
                    {
                        "标签": item.tag,
                        "尝试题数": item.attempted_problem_count,
                        "AC 题数": item.solved_problem_count,
                        "解题率": f"{item.solve_rate:.0%}",
                        "依据": item.reason,
                    }
                    for item in snapshot.training_focus.weak_tags
                ],
                hide_index=True,
            )
        else:
            render_empty_state(
                "现有提交样本还不足以判断薄弱标签。",
                next_step="继续训练并定期同步，样本充足后会自动计算。",
                title="暂无薄弱标签结论",
            )

difficulty_statistics = sorted(
    snapshot.statistics.difficulty_statistics,
    key=lambda item: (item.rating is None, item.rating or 0),
)
if difficulty_statistics:
    with st.container(border=True):
        st.subheader("按难度统计")
        st.bar_chart(
            {
                "难度": [
                    str(item.rating) if item.rating is not None else "未标"
                    for item in difficulty_statistics
                ],
                "尝试题数": [
                    item.attempted_problem_count for item in difficulty_statistics
                ],
                "AC 题数": [
                    item.solved_problem_count for item in difficulty_statistics
                ],
            },
            x="难度",
            y=["尝试题数", "AC 题数"],
        )

with st.container(border=True):
    st.subheader("待补题")
    if snapshot.training_focus.pending_problems:
        st.dataframe(
            [
                {
                    "题目": f"{item.contest_id}{item.problem_index}",
                    "名称": item.problem_name,
                    "WA 次数": item.wrong_answer_count,
                    "原因": item.reason,
                }
                for item in snapshot.training_focus.pending_problems
            ],
            hide_index=True,
        )
    else:
        st.success("目前没有待补题，继续保持。")
