"""错误画像：只统计用户已确认或亲自修正的错因。"""

from datetime import date

import streamlit as st

from algolens.dashboard_service import DashboardServiceError
from algolens.memory_service import MemoryService, MemoryServiceError
from ui_common import (
    get_current_user,
    get_dashboard_service,
    get_settings,
    render_actionable_error,
    render_empty_state,
)


def _format_source_ids(source_ids: tuple[int, ...]) -> str:
    """Format traceable review-error IDs for compact table display."""
    if not source_ids:
        return "无"
    return "、".join(f"#{source_id}" for source_id in source_ids)


settings = get_settings()
dashboard_service = get_dashboard_service()
current_user = get_current_user()
memory_service = MemoryService(
    settings.database_path,
    owner_profile_id=(
        current_user.profile_id if current_user is not None else None
    ),
)

st.subheader("错误画像")
st.caption(
    "只统计你已确认或亲自修正的错因；"
    "未确认和已否定的模型诊断不会出现在这里。"
)

try:
    snapshot = dashboard_service.load_snapshot(date.today())
    if snapshot is not None:
        profile = memory_service.build_error_profile(snapshot.profile.id)
        sources = memory_service.list_active_memory_records(snapshot.profile.id)
except (DashboardServiceError, MemoryServiceError) as exc:
    render_actionable_error(
        str(exc),
        next_step="按提示检查本地数据后刷新页面；必要时重新同步 Handle。",
        title="错误画像读取失败",
    )
    st.stop()

if snapshot is None:
    render_empty_state(
        "还没有可用于建立错误画像的 Codeforces 数据。",
        next_step="在侧边栏输入 Handle，并点击“同步最近提交”。",
        title="尚未同步 Handle",
    )
    st.stop()

if profile.total_confirmed_errors == 0:
    render_empty_state(
        "还没有已确认的错因，因此暂时不能形成个人错误画像。",
        next_step="完成一次题目复盘，并确认或修改候选诊断。",
        title="画像样本为空",
    )
    st.stop()

breakdown = profile.category_breakdown
with st.container(horizontal=True):
    st.metric("已确认错因", profile.total_confirmed_errors, border=True)
    st.metric(
        "算法知识占比",
        f"{breakdown.algorithm_knowledge_ratio:.0%}",
        border=True,
    )
    st.metric(
        "实现失误占比",
        f"{breakdown.implementation_ratio:.0%}",
        border=True,
    )
    st.metric("其他类型", breakdown.other_count, border=True)
st.caption(
    "算法知识与实现失误的占比只在这两类样本中计算；"
    f"画像生成时间：{profile.generated_at:%Y-%m-%d %H:%M UTC}。"
)

left, right = st.columns(2)
with left:
    with st.container(border=True):
        st.subheader("错误类型频次")
        st.bar_chart(
            {
                "错误类型": [item.error_type for item in profile.frequencies],
                "次数": [item.count for item in profile.frequencies],
            },
            x="错误类型",
            y="次数",
        )
        st.dataframe(
            [
                {
                    "错误类型": item.error_type,
                    "次数": item.count,
                    "来源记录": _format_source_ids(item.source_error_ids),
                }
                for item in profile.frequencies
            ],
            hide_index=True,
        )
with right:
    with st.container(border=True):
        st.subheader("近 60 天趋势")
        if profile.trends:
            direction_labels = {
                "increasing": "增加",
                "decreasing": "减少",
                "stable": "持平",
            }
            st.dataframe(
                [
                    {
                        "错误类型": item.error_type,
                        "最近 30 天": item.recent_count,
                        "前 30 天": item.previous_count,
                        "变化": item.change,
                        "趋势": direction_labels[item.direction],
                        "最近来源": _format_source_ids(
                            item.recent_source_error_ids
                        ),
                        "之前来源": _format_source_ids(
                            item.previous_source_error_ids
                        ),
                    }
                    for item in profile.trends
                ],
                hide_index=True,
            )
        else:
            render_empty_state(
                "近 60 天还没有足够的已确认错因可比较。",
                next_step="继续完成复盘并确认真实错因，趋势会自动更新。",
                title="暂无趋势",
            )

with st.container(border=True):
    st.subheader("我的提交前检查清单")
    for index, item in enumerate(profile.checklist, start=1):
        st.markdown(
            f"**{index}. {item.text}**  "
            f":blue-badge[{item.occurrence_count} 次确认]"
        )
        st.caption(f"来源：{_format_source_ids(item.source_error_ids)}")

st.subheader("历史复盘与来源")
st.caption("展开记录可查看画像结论的题目、错因和确认时间。")
for source in sources:
    error = source.error
    status_label = (
        "用户已修正" if error.user_status == "edited" else "用户已确认"
    )
    with st.expander(
        f"来源记录 #{error.id} · {source.problem_ref} · "
        f"{error.error_type} · {status_label}"
    ):
        st.markdown(f"**{error.error_type}**")
        st.write(error.summary)
        if source.problem_tags:
            st.caption(f"题目标签：{' · '.join(source.problem_tags)}")
        if error.evidence:
            st.markdown("**当时确认的代码证据**")
            for evidence in error.evidence:
                st.write(f"第 {evidence.line} 行：{evidence.reason}")
        confirmed_at = error.confirmed_at
        if confirmed_at is not None:
            st.caption(
                f"复盘 #{error.session_id} · "
                f"确认于 {confirmed_at:%Y-%m-%d %H:%M UTC}"
            )
