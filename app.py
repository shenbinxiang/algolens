"""AlgoLens Streamlit page composition and user-event entry point.

Business rules remain in ``src/algolens`` services; this file only renders
pages, collects input, and calls those services.
"""

import sys
from datetime import date
from pathlib import Path
from typing import Literal, get_args

import streamlit as st
from pydantic import ValidationError

# Keep the documented ``streamlit run app.py`` command working with the src layout.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from algolens.config import Settings, load_settings
from algolens.cf_client import CodeforcesClient, CodeforcesClientError
from algolens.database import DatabaseError, initialize_database
from algolens.dashboard_service import DashboardService, DashboardServiceError
from algolens.memory_service import MemoryService, MemoryServiceError
from algolens.models import (
    ImportedProblemStatement,
    LearningPace,
    ReviewAction,
    ReviewCompletionResult,
    ReviewError,
    ReviewErrorType,
    ReviewMessage,
    ReviewPageState,
    ReviewSessionDraft,
    ReviewTurnResult,
    ThinkingMode,
)
from algolens.problem_statement_client import ProblemStatementClient
from algolens.problemset_cache import ProblemsetCacheError, ProblemsetCacheService
from algolens.review_service import (
    ReviewProgressCallback,
    ReviewProgressEvent,
    ReviewProblemImportError,
    ReviewProblemImportService,
    ReviewService,
    ReviewServiceError,
    ReviewSessionService,
)
from algolens.sync_service import SubmissionSyncError, SubmissionSyncService
from algolens.tutor_agent import DeepSeekClient, DeepSeekClientError

THINKING_MODE_LABELS: dict[ThinkingMode, str] = {
    "fast": "快速响应",
    "deep": "深度思考",
}
LEARNING_PACE_LABELS: dict[LearningPace, str] = {
    "guided": "引导学习",
    "fast_locate": "快速定位",
    "deep_diagnosis": "深度诊断",
}
REVIEW_PROGRESS_LABELS = {
    "loading_review": "读取复盘记录",
    "retrieving_memory": "检索相关记忆",
    "building_context": "构建模型上下文",
    "waiting_model": "模型正在分析复盘材料",
    "validating_output": "校验模型输出",
    "repair_retry": "准备一次修复重试",
    "saving_result": "保存已校验结果",
    "completed": "处理完成",
}


def format_thinking_mode(thinking_mode: ThinkingMode) -> str:
    """Return the Chinese label shown for one persisted thinking mode."""
    return THINKING_MODE_LABELS[thinking_mode]


def format_learning_pace(learning_pace: LearningPace) -> str:
    """Return the Chinese label shown for one persisted learning pace."""
    return LEARNING_PACE_LABELS[learning_pace]


def render_thinking_mode_guidance(thinking_mode: ThinkingMode) -> None:
    """Explain the selected timeout and the safe progress boundary."""
    if thinking_mode == "deep":
        timeout_text = "深度思考最多等待 5 分钟"
    else:
        timeout_text = "快速响应最多等待 30 秒"
    st.caption(
        f"{timeout_text}；调用期间会显示真实处理阶段和等待时间，"
        "但不展示模型原始内部思维链。"
    )


def render_last_review_progress(session_id: int) -> None:
    """Render the latest completed timing retained for this browser tab."""
    progress = st.session_state.get(f"review_progress_{session_id}")
    if not isinstance(progress, dict):
        return
    total_ms = progress.get("total_ms")
    model_ms = progress.get("model_ms")
    repaired = progress.get("repaired")
    if not isinstance(total_ms, int) or not isinstance(repaired, bool):
        return
    model_text = (
        f"{model_ms / 1_000:.2f} 秒"
        if isinstance(model_ms, int)
        else "未返回"
    )
    with st.status(
        "上次 Tutor 处理已完成",
        state="complete",
        expanded=False,
        type="compact",
    ):
        retry_text = "；包含一次修复重试" if repaired else ""
        st.caption(
            f"总用时 {total_ms / 1_000:.2f} 秒；"
            f"模型调用耗时 {model_text}{retry_text}。"
        )


def render_handle_sync(settings: Settings) -> None:
    """Render the Codeforces Handle input and its submission sync feedback."""
    st.subheader("同步 Codeforces 提交")
    if settings.codeforces_auth_enabled:
        st.caption(
            "已启用本人认证同步：将获取最近 1000 条提交及可用源码，"
            "源码只保存在本机。"
        )
    else:
        st.caption(
            "当前为匿名同步，只获取最近 1000 条公开提交元数据；"
            "配置本人的 CF API Key/Secret 后可同步源码。"
        )
    handle = st.text_input(
        "Codeforces Handle",
        key="cf_handle",
        placeholder="例如：tourist",
    )

    if not st.button("同步最近提交", type="primary"):
        return

    with st.spinner("正在从 Codeforces 获取并保存提交记录……"):
        try:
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
            ) as client:
                result = SubmissionSyncService(
                    settings.database_path, client
                ).sync_handle(handle)
        except (CodeforcesClientError, SubmissionSyncError) as exc:
            st.error(str(exc))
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
    if settings.codeforces_auth_enabled:
        st.info(
            f"本次已确认并保存 {result.source_submissions} 条本人源码；"
            "可在题目复盘中选择提交进行预填。"
        )
    st.info("提交记录已保存在本机。下一步可在数据看板查看训练统计。")


def render_dashboard(service: DashboardService) -> None:
    """Render objective submission statistics and deterministic training findings."""
    snapshot = service.load_snapshot(date.today())
    if snapshot is None:
        st.info("先输入并同步 Codeforces Handle，之后这里会显示你的训练数据。")
        return

    st.subheader(f"{snapshot.profile.cf_handle} 的训练概览")
    if snapshot.profile.last_synced_at is not None:
        st.caption(f"最近同步：{snapshot.profile.last_synced_at:%Y-%m-%d %H:%M UTC}")

    with st.container(horizontal=True):
        st.metric("当前 rating", snapshot.profile.current_rating or "暂无")
        st.metric("AC 题数", snapshot.statistics.solved_problem_count)
        st.metric("待补题", len(snapshot.training_focus.pending_problems))
        st.metric("薄弱标签", len(snapshot.training_focus.weak_tags))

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
                            "难度": item.rating or "未标",
                        }
                        for item in snapshot.statistics.recent_submissions
                    ],
                    hide_index=True,
                )
            else:
                st.info("还没有可统计的提交记录。")
    with right:
        with st.container(border=True):
            st.subheader("薄弱标签")
            if snapshot.training_focus.weak_tags:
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
                st.info("暂未发现样本充足的薄弱标签。")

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


def render_today_training(settings: Settings, service: DashboardService) -> None:
    """Render today's persisted training plan and its completion controls."""
    today = date.today()
    snapshot = service.load_snapshot(today)
    st.subheader(f"今日训练 · {today.isoformat()}")
    if snapshot is None:
        st.info("请先在数据看板同步 Codeforces Handle。")
        return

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
        return

    for item in snapshot.daily_plan_items:
        with st.container(border=True):
            title = item.task_type.replace("_", " ")
            problem_label = (
                f"{item.problem.contest_id}{item.problem.problem_index} · {item.problem.name}"
                if item.problem is not None
                else "题目已不可用"
            )
            st.markdown(f"**{title}** · {problem_label}")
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
                st.caption(f"状态：{item.status}")


def render_review_page(
    settings: Settings,
    dashboard_service: DashboardService,
) -> None:
    """Render persisted review input and the autonomous Tutor conversation."""
    st.subheader("题目复盘")
    st.caption(
        "导入或填写题面和自己的代码，Tutor 会根据材料自主组织回复。"
    )
    if not settings.deepseek_enabled:
        st.warning(
            "未配置 DeepSeek API Key：已有复盘仍可查看，"
            "继续对话或生成结束诊断前请在本地配置 "
            "DEEPSEEK_API_KEY。"
        )

    notice = st.session_state.pop("review_notice", None)
    if notice:
        st.success(notice)

    snapshot = dashboard_service.load_snapshot(date.today())
    if snapshot is None:
        st.info(
            "请先在数据看板同步 Codeforces Handle，再开始题目复盘。"
        )
        return

    session_service = ReviewSessionService(settings.database_path)
    memory_service = MemoryService(settings.database_path)
    try:
        page_state = session_service.load_latest_active(snapshot.profile.id)
    except (ReviewServiceError, MemoryServiceError) as exc:
        st.error(str(exc))
        return

    if page_state is None:
        try:
            candidate = memory_service.load_latest_candidate(snapshot.profile.id)
        except MemoryServiceError as exc:
            st.error(str(exc))
            return
        if candidate is not None:
            render_candidate_feedback(memory_service, candidate)
            return
        render_review_start_form(
            settings,
            session_service,
            snapshot.profile.id,
        )
        return
    render_active_review(settings, session_service, page_state)


def render_review_start_form(
    settings: Settings,
    session_service: ReviewSessionService,
    profile_id: int,
) -> None:
    """Render and submit the manual problem context required by the MVP."""
    try:
        default_learning_pace = session_service.load_default_learning_pace(
            profile_id
        )
        default_thinking_mode = session_service.load_default_thinking_mode(
            profile_id
        )
        source_submissions = session_service.list_source_submissions(profile_id)
    except ReviewServiceError as exc:
        st.error(str(exc))
        return

    source_by_id = {
        submission.submission_id: submission
        for submission in source_submissions
    }
    selected_source_id: int | None = None
    if source_submissions:
        selected_source_id = st.selectbox(
            "从本人 Codeforces 提交预填（可选）",
            options=(None, *source_by_id),
            format_func=lambda submission_id: (
                "不导入，手动填写"
                if submission_id is None
                else (
                    f"{source_by_id[submission_id].problem_ref} · "
                    f"{source_by_id[submission_id].problem_name} · "
                    f"{source_by_id[submission_id].verdict or '未知 verdict'}"
                )
            ),
            key="review_source_submission_id",
            help="这里只列出认证同步并确认属于当前 Handle 的本地源码。",
        )
    elif settings.codeforces_auth_enabled:
        st.caption("尚无可预填源码；请先在数据看板完成一次本人认证同步。")
    else:
        st.caption("当前没有本人源码，仍可继续手动填写复盘材料。")

    selected_source = (
        source_by_id.get(selected_source_id)
        if selected_source_id is not None
        else None
    )
    source_widget_suffix = selected_source_id or "manual"

    preview_state_key = "problem_statement_import_preview"
    preview: ImportedProblemStatement | None = None
    raw_preview = st.session_state.get(preview_state_key)
    if isinstance(raw_preview, dict):
        try:
            preview = ImportedProblemStatement.model_validate(raw_preview)
        except ValidationError:
            st.session_state.pop(preview_state_key, None)
    if (
        preview is not None
        and selected_source is not None
        and (
            preview.contest_id != selected_source.contest_id
            or preview.problem_index != selected_source.problem_index
        )
    ):
        preview = None
        st.session_state.pop(preview_state_key, None)
        st.warning("已切换本人提交，请重新导入同一道题的题面。")

    default_import_url = (
        "https://codeforces.com/contest/"
        f"{selected_source.contest_id}/problem/{selected_source.problem_index}"
        if selected_source is not None
        else ""
    )
    problem_url = st.text_input(
        "Codeforces 题目链接",
        value=default_import_url,
        placeholder="例如：https://codeforces.com/contest/1/problem/A",
        key=f"problem_statement_url_{source_widget_suffix}",
    )
    import_clicked = st.button(
        "导入并预览",
        key=f"import_problem_statement_{source_widget_suffix}",
        icon=":material/download:",
    )

    if import_clicked:
        st.session_state.pop(preview_state_key, None)
        with st.spinner("正在确认比赛状态并清洗公开题面……"):
            try:
                with CodeforcesClient(
                    str(settings.codeforces_api_base_url)
                ) as contest_client, ProblemStatementClient() as statement_client:
                    imported = ReviewProblemImportService(
                        contest_client,
                        statement_client,
                    ).import_from_url(problem_url)
                if (
                    selected_source is not None
                    and (
                        imported.contest_id != selected_source.contest_id
                        or imported.problem_index
                        != selected_source.problem_index
                    )
                ):
                    raise ReviewProblemImportError(
                        "导入链接与当前选择的本人提交不是同一道题，请检查链接。"
                    )
            except ReviewProblemImportError as exc:
                st.error(f"{exc} 手动输入仍可继续使用。")
            else:
                st.session_state[preview_state_key] = imported.model_dump(
                    mode="json"
                )
                st.rerun()

    if preview is not None:
        with st.container(border=True):
            st.subheader(f"题面预览：{preview.problem_ref} · {preview.title}")
            st.caption("以下内容来自公开题面并已清洗；开始复盘前仍可修改。")
            st.markdown("**输入说明**")
            st.write(preview.input_text)
            st.markdown("**输出说明**")
            st.write(preview.output_text)
            if preview.samples:
                st.markdown("**样例**")
                for number, sample in enumerate(preview.samples, start=1):
                    st.caption(f"样例 {number} 输入")
                    st.code(sample.input_text, language=None)
                    st.caption(f"样例 {number} 输出")
                    st.code(sample.output_text, language=None)
            if st.button(
                "清除导入，改为手动填写",
                key="clear_problem_statement_preview",
                icon=":material/close:",
            ):
                st.session_state.pop(preview_state_key, None)
                st.rerun()

    imported_verdict = selected_source.verdict if selected_source else None
    verdict_options = [
        "尚未提交",
        "OK",
        "WRONG_ANSWER",
        "TIME_LIMIT_EXCEEDED",
        "RUNTIME_ERROR",
        "COMPILATION_ERROR",
        "其他",
    ]
    if imported_verdict and imported_verdict not in verdict_options:
        verdict_options.insert(1, imported_verdict)
    default_verdict = imported_verdict or "尚未提交"
    context_widget_suffix = (
        f"{source_widget_suffix}_{preview.contest_id}_{preview.problem_index}"
        if preview is not None
        else str(source_widget_suffix)
    )
    imported_statement_value = (
        {"value": preview.statement_text} if preview is not None else {}
    )
    imported_constraints_value = (
        {"value": preview.constraints_text} if preview is not None else {}
    )

    with st.form("review_start_form"):
        problem_ref = st.text_input(
            "题目编号或链接",
            value=(
                preview.problem_ref
                if preview is not None
                else selected_source.problem_ref if selected_source else ""
            ),
            placeholder="例如：Codeforces 1A",
            max_chars=500,
            key=f"review_problem_ref_{context_widget_suffix}",
        )
        statement_text = st.text_area(
            "题面",
            placeholder=(
                "粘贴题目描述；提交源码预填不包含题面。"
            ),
            height=160,
            max_chars=50_000,
            **imported_statement_value,
        )
        constraints_text = st.text_area(
            "数据范围",
            placeholder="例如：1 ≤ n, m ≤ 10^9",
            height=100,
            max_chars=10_000,
            **imported_constraints_value,
        )
        initial_approach = st.text_area(
            "我的思路",
            placeholder="写下你已经想到的做法和不确定的地方。",
            height=120,
            max_chars=10_000,
        )
        source_code = st.text_area(
            "C++ 代码或关键片段",
            value=selected_source.source_code if selected_source else "",
            placeholder="代码仅保存在本机，不会在 AlgoLens 中执行。",
            height=220,
            max_chars=50_000,
            key=f"review_source_code_{source_widget_suffix}",
        )
        verdict = st.selectbox(
            "当前状态或 verdict",
            verdict_options,
            index=verdict_options.index(default_verdict),
            key=f"review_verdict_{source_widget_suffix}",
        )
        learning_pace = st.segmented_control(
            "学习节奏",
            options=tuple(LEARNING_PACE_LABELS),
            default=default_learning_pace,
            format_func=format_learning_pace,
            required=True,
            key="new_review_learning_pace",
            help=(
                "引导学习偏重启发；快速定位偏重直接指出问题；"
                "深度诊断偏重系统分析。它们是表达偏好，不限制回复结构。"
            ),
        )
        thinking_mode = st.segmented_control(
            "模型思考模式",
            options=tuple(THINKING_MODE_LABELS),
            default=default_thinking_mode,
            format_func=format_thinking_mode,
            required=True,
            key="new_review_thinking_mode",
            help=(
                "快速响应优先低延迟，最多等待 30 秒；"
                "深度思考使用更强模型，最多等待 5 分钟。"
            ),
        )
        render_thinking_mode_guidance(thinking_mode)
        outside_live_contest = st.checkbox(
            "我确认这不是正在进行中的比赛题；AlgoLens 不提供赛中 AI 辅助。"
        )
        import_confirmed = (
            st.checkbox(
                "我已核对导入的题面、输入输出、数据范围和样例。",
                key=f"confirm_statement_import_{context_widget_suffix}",
            )
            if preview is not None
            else True
        )
        submitted = st.form_submit_button(
            "开始复盘",
            type="primary",
            icon=":material/play_arrow:",
            disabled=not settings.deepseek_enabled,
        )

    if not submitted:
        return
    if not outside_live_contest:
        st.error("请确认比赛已经结束，再开始 AI 复盘。")
        return
    if not import_confirmed:
        st.error("请先核对并确认导入内容；也可以直接修改文本框。")
        return
    required_inputs = {
        "题目编号或链接": problem_ref,
        "题面": statement_text,
        "数据范围": constraints_text,
        "我的思路": initial_approach,
        "代码": source_code,
    }
    missing = [label for label, value in required_inputs.items() if not value.strip()]
    if missing:
        st.error(f"请完整填写：{'、'.join(missing)}。")
        return
    try:
        draft = ReviewSessionDraft(
            problem_id=(selected_source.problem_id if selected_source else None),
            problem_ref=problem_ref.strip(),
            statement_text=statement_text.strip(),
            constraints_text=constraints_text.strip(),
            source_code=source_code.strip(),
            initial_approach=initial_approach.strip(),
            verdict=None if verdict == "尚未提交" else verdict,
            learning_pace=learning_pace,
            thinking_mode=thinking_mode,
        )
        page_state = session_service.create_session(profile_id, draft)
    except (ValidationError, ReviewServiceError):
        st.error("复盘输入无效，请检查各字段长度后重试。")
        return

    try:
        run_review_turn_with_status(
            settings,
            page_state.session.id,
            hint_increase_limit=0,
            pseudocode_unlocked=False,
        )
    except (ReviewServiceError, DeepSeekClientError) as exc:
        st.error(f"{exc} 你填写的内容已保存在本机，可稍后继续。")
        return
    st.rerun()


def render_active_review(
    settings: Settings,
    session_service: ReviewSessionService,
    page_state: ReviewPageState,
) -> None:
    """Render one restored active conversation and its allowed actions."""
    session = page_state.session
    selected_learning_pace = st.segmented_control(
        "学习节奏",
        options=tuple(LEARNING_PACE_LABELS),
        default=session.learning_pace,
        format_func=format_learning_pace,
        required=True,
        key=f"learning_pace_{session.id}",
        help="修改后从下一次 Tutor 调用开始生效，并作为新复盘的默认值。",
    )
    if selected_learning_pace != session.learning_pace:
        try:
            session_service.update_learning_pace(
                session.id,
                selected_learning_pace,
            )
        except (ReviewServiceError, ValueError) as exc:
            st.error(str(exc))
            return
        st.rerun()

    selected_thinking_mode = st.segmented_control(
        "模型思考模式",
        options=tuple(THINKING_MODE_LABELS),
        default=session.thinking_mode,
        format_func=format_thinking_mode,
        required=True,
        key=f"thinking_mode_{session.id}",
        help=(
            "修改后从下一次 Tutor 调用开始生效，并作为新复盘的默认值。"
            "快速响应最多等待 30 秒；深度思考最多等待 5 分钟。"
        ),
    )
    render_thinking_mode_guidance(selected_thinking_mode)
    if selected_thinking_mode != session.thinking_mode:
        try:
            session_service.update_thinking_mode(
                session.id,
                selected_thinking_mode,
            )
        except (ReviewServiceError, ValueError) as exc:
            st.error(str(exc))
            return
        st.rerun()

    with st.container(border=True):
        st.markdown(f"**{session.problem_ref}**")
        st.caption("Tutor 会根据当前材料自主组织分析、解释、问题和建议。")
        with st.expander("查看本次复盘材料"):
            st.markdown("**题面**")
            st.write(session.statement_text)
            st.markdown("**数据范围**")
            st.write(session.constraints_text)
            st.markdown("**最初思路**")
            st.write(session.initial_approach)
            st.markdown("**代码（仅展示，不执行）**")
            st.code(session.source_code, language="cpp")

    render_last_review_progress(session.id)

    with st.container(height=420, border=True):
        if not page_state.messages:
            st.info(
                "会话已保存，但还没有 Tutor 消息。可以重新开始引导。"
            )
        for message in page_state.messages:
            if message.role == "system_event":
                st.caption(f"系统记录：{message.content}")
                continue
            with st.chat_message(message.role):
                st.write(message.content)

    model_enabled = settings.deepseek_enabled
    retry_options = session_service.get_retry_options(page_state)
    if retry_options is not None:
        st.warning(
            "上一轮操作已经保存在本机，但还没有 Tutor 回复。"
            "你可以重试、补充说明，或者直接结束并保留当前记录。"
        )
        with st.container(horizontal=True):
            retry_turn = st.button(
                "重试本轮",
                type="primary",
                icon=":material/refresh:",
                disabled=not model_enabled,
            )
            direct_end = st.button(
                "直接结束",
                key=f"direct_end_pending_{session.id}",
                icon=":material/stop_circle:",
                help="保存当前会话，但不调用模型生成候选错因。",
            )
        if direct_end:
            end_review_without_candidate(session_service, session.id)
            return
        if retry_turn:
            try:
                run_review_turn_with_status(
                    settings,
                    session.id,
                    hint_increase_limit=retry_options.hint_increase_limit,
                    pseudocode_unlocked=retry_options.pseudocode_unlocked,
                )
            except (ReviewServiceError, DeepSeekClientError) as exc:
                st.error(f"{exc} 已保存的操作仍可继续重试。")
                return
            st.rerun()
        st.caption(
            "等待期间可点击停止按钮；停止只中断本地等待，"
            "不会保存未完成的 Tutor 回复。"
        )
        answer = st.chat_input(
            "补充说明或换一种问法",
            key=f"review_retry_answer_{session.id}",
            max_chars=5_000,
            disabled=not model_enabled,
            submit_mode="stop",
        )
        if answer:
            submit_review_action(
                settings,
                session_service,
                session.id,
                "answer",
                content=answer,
            )
        return

    if not any(message.role == "assistant" for message in page_state.messages):
        if st.button(
            "重新开始引导",
            icon=":material/refresh:",
            disabled=not model_enabled,
        ):
            try:
                run_review_turn_with_status(
                    settings,
                    session.id,
                    hint_increase_limit=0,
                    pseudocode_unlocked=page_state.pseudocode_unlocked,
                )
            except (ReviewServiceError, DeepSeekClientError) as exc:
                st.error(str(exc))
                return
            st.rerun()

    with st.container(horizontal=True):
        more_hint = st.button(
            "再提示一点",
            key=f"more_hint_{session.id}",
            icon=":material/lightbulb:",
            disabled=not model_enabled,
        )
        different_angle = st.button(
            "换个角度",
            key=f"different_angle_{session.id}",
            icon=":material/sync_alt:",
            disabled=not model_enabled,
        )
        stuck = st.button(
            "我卡住了",
            key=f"stuck_{session.id}",
            icon=":material/help:",
            disabled=not model_enabled,
        )
        end_review = st.button(
            "结束并生成错因",
            key=f"complete_review_{session.id}",
            icon=":material/stop_circle:",
            disabled=not model_enabled,
        )
        direct_end = st.button(
            "直接结束",
            key=f"direct_end_{session.id}",
            icon=":material/stop_circle:",
            help="保存当前会话，但不调用模型生成候选错因。",
        )

    selected_action: ReviewAction | None = None
    if more_hint:
        selected_action = "more_hint"
    elif different_angle:
        selected_action = "different_angle"
    elif stuck:
        selected_action = "stuck"

    if selected_action is not None:
        submit_review_action(
            settings,
            session_service,
            session.id,
            selected_action,
        )
        return
    if direct_end:
        end_review_without_candidate(session_service, session.id)
        return
    if end_review:
        with st.spinner("正在生成候选错因并结束复盘……"):
            try:
                complete_review_with_candidate(settings, session.id)
            except (MemoryServiceError, DeepSeekClientError) as exc:
                st.error(str(exc))
                return
        st.session_state["review_notice"] = (
            "复盘已结束，请确认候选错因后再进入长期画像。"
        )
        st.rerun()

    answer = st.chat_input(
        "继续说说你的想法或追问 Tutor",
        key=f"review_answer_{session.id}",
        max_chars=5_000,
        disabled=not model_enabled,
        submit_mode="stop",
    )
    if answer:
        submit_review_action(
            settings,
            session_service,
            session.id,
            "answer",
            content=answer,
        )


def submit_review_action(
    settings: Settings,
    session_service: ReviewSessionService,
    session_id: int,
    action: ReviewAction,
    *,
    content: str | None = None,
) -> None:
    """Save one page action, call Tutor, and rerun after a valid response."""
    try:
        action_result = session_service.record_action(
            session_id,
            action,
            content=content,
        )
    except ReviewServiceError as exc:
        st.error(str(exc))
        return

    try:
        run_review_turn_with_status(
            settings,
            session_id,
            hint_increase_limit=action_result.hint_increase_limit,
            pseudocode_unlocked=action_result.pseudocode_unlocked,
        )
    except (ReviewServiceError, DeepSeekClientError) as exc:
        st.error(f"{exc} 你的操作已保存在本机，可以稍后重试。")
        return
    st.rerun()


def end_review_without_candidate(
    session_service: ReviewSessionService,
    session_id: int,
) -> None:
    """Complete a local review without requiring a model-generated diagnosis."""
    try:
        session_service.complete_session(session_id)
    except ReviewServiceError as exc:
        st.error(str(exc))
        return
    st.session_state["review_notice"] = (
        "复盘记录已保存并结束；本次未生成候选错因。"
    )
    st.rerun()


def run_review_turn(
    settings: Settings,
    session_id: int,
    *,
    hint_increase_limit: Literal[0, 1],
    pseudocode_unlocked: bool,
    progress: ReviewProgressCallback | None = None,
) -> ReviewTurnResult:
    """Call the isolated Tutor client for one page-triggered conversation turn."""
    with DeepSeekClient(settings) as client:
        return ReviewService(settings.database_path, client).run_turn(
            session_id,
            hint_increase_limit=hint_increase_limit,
            pseudocode_unlocked=pseudocode_unlocked,
            progress=progress,
        )


def run_review_turn_with_status(
    settings: Settings,
    session_id: int,
    *,
    hint_increase_limit: Literal[0, 1],
    pseudocode_unlocked: bool,
) -> ReviewTurnResult:
    """Run one turn while rendering real stages and locally measured timing."""
    status = st.status("准备处理复盘……", expanded=True)
    latest_event: ReviewProgressEvent | None = None
    latest_step: tuple[str, int | None] | None = None

    def report(event: ReviewProgressEvent) -> None:
        nonlocal latest_event, latest_step
        latest_event = event
        label = REVIEW_PROGRESS_LABELS[event.stage]
        if event.attempt is not None and event.stage in {
            "waiting_model",
            "validating_output",
        }:
            label = f"{label}（第 {event.attempt} 次）"
        elapsed_text = f"已用时 {event.elapsed_ms / 1_000:.2f} 秒"
        status.update(label=f"{label} · {elapsed_text}", state="running")
        step = (event.stage, event.attempt)
        if step != latest_step:
            status.write(f"{label} · {elapsed_text}")
            if event.stage == "waiting_model":
                status.caption(
                    "模型正在分析题面、思路和代码；"
                    "快速响应最多等待 30 秒，深度思考最多等待 5 分钟。"
                    "这里只展示真实处理阶段和等待时间，"
                    "不展示模型原始内部思维链。"
                )
                status.caption(
                    "如需停止，可使用输入框的停止按钮或页面右上角 Stop；"
                    "未完成回复不会写入本地会话。"
                )
            latest_step = step

    try:
        result = run_review_turn(
            settings,
            session_id,
            hint_increase_limit=hint_increase_limit,
            pseudocode_unlocked=pseudocode_unlocked,
            progress=report,
        )
    except (ReviewServiceError, DeepSeekClientError):
        status.update(
            label="处理未完成，未保存 Tutor 回复",
            state="error",
            expanded=True,
        )
        raise

    if latest_event is None:
        raise ReviewServiceError("未收到处理进度，请稍后重试。")
    model_ms = latest_event.model_latency_ms
    model_text = (
        f"{model_ms / 1_000:.2f} 秒" if model_ms is not None else "未返回"
    )
    status.caption(
        f"总用时 {latest_event.elapsed_ms / 1_000:.2f} 秒；"
        f"模型调用耗时 {model_text}。"
    )
    status.update(
        label="Tutor 处理完成",
        state="complete",
        expanded=False,
    )
    st.session_state[f"review_progress_{session_id}"] = {
        "total_ms": latest_event.elapsed_ms,
        "model_ms": model_ms,
        "repaired": result.repaired,
    }
    return result


def complete_review_with_candidate(
    settings: Settings,
    session_id: int,
) -> ReviewCompletionResult:
    """Generate a validated candidate before marking the review completed."""
    with DeepSeekClient(settings) as client:
        return MemoryService(settings.database_path, client).complete_review(
            session_id
        )


def render_candidate_feedback(
    memory_service: MemoryService,
    candidate: ReviewError,
) -> None:
    """Render confirm, reject, and edit controls for one inactive candidate."""
    st.subheader("确认本次错因")
    st.info(
        "以下内容目前只是候选诊断，不会进入你的长期画像。"
    )
    with st.container(border=True):
        st.markdown(f"**{candidate.error_type}**")
        st.write(candidate.summary)
        st.caption(f"模型诊断置信度：{candidate.confidence:.0%}（仅供参考）")
        if candidate.evidence:
            st.markdown("**代码证据**")
            for evidence in candidate.evidence:
                st.write(f"第 {evidence.line} 行：{evidence.reason}")

        with st.container(horizontal=True):
            confirmed = st.button(
                "诊断准确",
                key=f"confirm_error_{candidate.id}",
                type="primary",
                icon=":material/check:",
            )
            rejected = st.button(
                "诊断不准确",
                key=f"reject_error_{candidate.id}",
                icon=":material/close:",
            )

    if confirmed or rejected:
        try:
            if confirmed:
                memory_service.confirm_candidate(candidate.id)
                notice = "已确认错因，它现在可以进入长期画像。"
            else:
                memory_service.reject_candidate(candidate.id)
                notice = "已否定诊断，它会保留用于评测，但不会进入长期画像。"
        except MemoryServiceError as exc:
            st.error(str(exc))
            return
        st.session_state["review_notice"] = notice
        st.rerun()

    error_types = get_args(ReviewErrorType)
    with st.expander("需要修改后再确认？"):
        with st.form(f"edit_candidate_{candidate.id}"):
            edited_error_type = st.selectbox(
                "真实错误类型",
                error_types,
                index=error_types.index(candidate.error_type),
            )
            edited_summary = st.text_area(
                "修改后的错因说明",
                value=candidate.summary,
                max_chars=2_000,
            )
            edited = st.form_submit_button(
                "保存修改并确认",
                icon=":material/edit:",
            )
        if edited:
            try:
                memory_service.edit_candidate(
                    candidate.id,
                    error_type=edited_error_type,
                    summary=edited_summary.strip(),
                )
            except MemoryServiceError as exc:
                st.error(str(exc))
                return
            st.session_state["review_notice"] = (
                "已按你的修改保存错因，它现在可以进入长期画像。"
            )
            st.rerun()


def render_error_profile_page(
    dashboard_service: DashboardService,
    memory_service: MemoryService,
) -> None:
    """Render a traceable profile built only from user-approved diagnoses."""
    snapshot = dashboard_service.load_snapshot(date.today())
    st.subheader("错误画像")
    st.caption(
        "只统计你已确认或亲自修正的错因；"
        "未确认和已否定的模型诊断不会出现在这里。"
    )
    if snapshot is None:
        st.info("请先在数据看板同步 Codeforces Handle。")
        return

    profile = memory_service.build_error_profile(snapshot.profile.id)
    sources = memory_service.list_active_memory_records(snapshot.profile.id)
    if profile.total_confirmed_errors == 0:
        st.info(
            "还没有已确认的错因。"
            "完成一次题目复盘并确认诊断后，这里才会形成画像。"
        )
        return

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
                st.info("近 60 天还没有可比较的已确认错因。")

    with st.container(border=True):
        st.subheader("我的提交前检查清单")
        for index, item in enumerate(profile.checklist, start=1):
            st.markdown(f"**{index}. {item.text}**")
            st.caption(
                f"来自 {item.occurrence_count} 次已确认错因："
                f"{_format_source_ids(item.source_error_ids)}"
            )

    st.subheader("历史复盘与来源")
    st.caption("展开记录可查看画像结论的题目、错因和确认时间。")
    for source in sources:
        error = source.error
        status_label = (
            "用户已修正" if error.user_status == "edited" else "用户已确认"
        )
        with st.expander(
            f"来源记录 #{error.id} · {source.problem_ref} · {status_label}"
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


def _format_source_ids(source_ids: tuple[int, ...]) -> str:
    """Format traceable review-error IDs for compact table display."""
    if not source_ids:
        return "无"
    return "、".join(f"#{source_id}" for source_id in source_ids)


def render_app(settings: Settings) -> None:
    """Render AlgoLens using already validated application settings."""
    st.set_page_config(page_title="AlgoLens", page_icon="🔭", layout="wide")
    st.title("AlgoLens")
    st.caption("Codeforces 训练复盘与长期错误画像 Agent")

    dashboard, review, memory, plan = st.tabs(
        ["数据看板", "题目复盘", "错误画像", "今日训练"]
    )
    dashboard_service = DashboardService(settings.database_path)

    with dashboard:
        render_handle_sync(settings)
        try:
            render_dashboard(dashboard_service)
        except DashboardServiceError as exc:
            st.error(str(exc))
    with review:
        try:
            render_review_page(settings, dashboard_service)
        except DashboardServiceError as exc:
            st.error(str(exc))
    with memory:
        try:
            render_error_profile_page(
                dashboard_service,
                MemoryService(settings.database_path),
            )
        except (DashboardServiceError, MemoryServiceError) as exc:
            st.error(str(exc))
    with plan:
        try:
            render_today_training(settings, dashboard_service)
        except DashboardServiceError as exc:
            st.error(str(exc))


def main() -> None:
    """Load validated settings and render the initial application shell."""
    try:
        settings = load_settings()
    except ValidationError:
        st.error(
            "配置无效，请检查 .env 中的 URL、模型名、数据库路径、"
            "CF 凭据是否成对填写以及 APP_ENV。"
        )
        st.stop()

    try:
        initialize_database(settings.database_path)
    except DatabaseError:
        st.error("无法初始化本地数据库，请检查 DATABASE_PATH 及其目录的写入权限。")
        st.stop()

    render_app(settings)


if __name__ == "__main__":
    main()
