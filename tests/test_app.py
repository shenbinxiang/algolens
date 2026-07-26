"""Streamlit interaction tests for the multipage AlgoLens app shell."""

from __future__ import annotations

import base64
import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from algolens.cf_client import CodeforcesClient, CodeforcesTransportError
from algolens.dashboard_service import DashboardService, DashboardServiceError
from algolens.database import (
    DailyPlanRepository,
    ProblemRepository,
    ReviewErrorRepository,
    ReviewMessageRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    CodeforcesProblem,
    DailyPlanItem,
    DailyTrainingPlan,
    DeepSeekCallResult,
    RecommendationProblem,
    ReviewErrorDraft,
    ReviewErrorEdit,
    ReviewMessageDraft,
    ReviewSessionDraft,
    ImportedProblemStatement,
)
from algolens.review_service import ReviewProblemImportError, ReviewProblemImportService
from algolens.tutor_agent import DeepSeekClient, DeepSeekTimeoutError


def _start_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    deepseek_enabled: bool = False,
    codeforces_authenticated: bool = False,
    page: str = "app_pages/dashboard.py",
) -> AppTest:
    """Start the app with an isolated local database on the given page."""
    for name in (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL_FAST",
        "DEEPSEEK_MODEL_PRO",
        "DEEPSEEK_TIMEOUT_FAST_SECONDS",
        "DEEPSEEK_TIMEOUT_DEEP_SECONDS",
        "CODEFORCES_API_BASE_URL",
        "CODEFORCES_API_KEY",
        "CODEFORCES_API_SECRET",
        "APP_ENV",
    ):
        monkeypatch.delenv(name, raising=False)
    if deepseek_enabled:
        monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key-not-real")
    if codeforces_authenticated:
        monkeypatch.setenv("CODEFORCES_API_KEY", "fake-cf-key")
        monkeypatch.setenv("CODEFORCES_API_SECRET", "fake-cf-secret")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "app.db"))
    app = AppTest.from_file("app.py").run()
    if page != "app_pages/dashboard.py":
        app = app.switch_page(page).run()
    return app


def _insert_profile(database_path: Path) -> int:
    """Create a synthetic local profile so the review tab is available."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        with connection:
            return int(
                connection.execute(
                    """
                    INSERT INTO profiles (cf_handle, created_at, updated_at)
                    VALUES ('practice_user', ?, ?)
                    """,
                    ("2026-07-22T06:00:00Z", "2026-07-22T06:00:00Z"),
                ).lastrowid
            )


def _insert_daily_plan(database_path: Path, *, remove_problem: bool = False) -> None:
    """Save a synthetic three-type plan, optionally removing its only problem."""
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)
    task_specs = (
        ("upsolve", 1, "A"),
        ("weak_tag", 2, "B1"),
        ("stretch", 3, "C"),
    )
    if remove_problem:
        task_specs = task_specs[:1]

    with connect_database(database_path) as connection:
        with connection:
            problem_repository = ProblemRepository(connection)
            for _task_type, contest_id, problem_index in task_specs:
                problem_repository.upsert(
                    CodeforcesProblem(
                        contestId=contest_id,
                        index=problem_index,
                        name=f"Problem {contest_id}{problem_index}",
                        rating=1000,
                        tags=["implementation"],
                    ),
                    created_at,
                )
            DailyPlanRepository(connection).replace(
                profile_id,
                DailyTrainingPlan(
                    plan_date=date.today(),
                    items=tuple(
                        DailyPlanItem(
                            task_type=task_type,
                            problem=RecommendationProblem(
                                contest_id=contest_id,
                                problem_index=problem_index,
                                name=f"Problem {contest_id}{problem_index}",
                            ),
                            reason=f"{task_type} reason",
                            score=50,
                        )
                        for task_type, contest_id, problem_index in task_specs
                    ),
                ),
                created_at,
            )
            if remove_problem:
                connection.execute(
                    "DELETE FROM problems WHERE contest_id = ? AND problem_index = ?",
                    (task_specs[0][1], task_specs[0][2]),
                )


def _insert_source_submission(database_path: Path, profile_id: int) -> None:
    """Save one synthetic authenticated source row for review prefilling."""
    with connect_database(database_path) as connection:
        with connection:
            problem_id = int(
                connection.execute(
                    """
                    INSERT INTO problems (
                        contest_id, problem_index, name, tags_json, updated_at
                    ) VALUES (1, 'A', 'Theatre Square', '[]', ?)
                    """,
                    ("2026-07-22T06:00:00Z",),
                ).lastrowid
            )
            connection.execute(
                """
                INSERT INTO submissions (
                    submission_id, profile_id, problem_id, verdict, source_code,
                    source_synced_at, submitted_at, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    101,
                    profile_id,
                    problem_id,
                    "WRONG_ANSWER",
                    "int answer = 0;",
                    "2026-07-22T06:00:00Z",
                    "2026-07-22T05:00:00Z",
                    "2026-07-22T06:00:00Z",
                ),
            )


def _fill_review_form(app: AppTest) -> None:
    """Fill the review form with small synthetic, non-executable inputs."""
    next(item for item in app.text_input if item.label == "题目编号或链接").set_value(
        "Codeforces 1A"
    )
    next(item for item in app.text_area if item.label == "题面").set_value(
        "给定 n，检查一个判断。"
    )
    next(item for item in app.text_area if item.label == "数据范围").set_value(
        "1 <= n <= 10"
    )
    next(item for item in app.text_area if item.label == "我的思路").set_value(
        "我准备直接计算答案。"
    )
    next(
        item for item in app.text_area if item.label == "C++ 代码或关键片段"
    ).set_value("int answer = n;")


def _insert_review_error(
    database_path: Path,
    profile_id: int,
    *,
    problem_ref: str,
    error_type: str,
    summary: str,
    status: str,
    created_at: datetime,
) -> int:
    """Create one synthetic review diagnosis for error-profile page tests."""
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref=problem_ref,
                    statement_text="synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="synthetic line",
                    initial_approach="synthetic approach",
                ),
                created_at,
            )
            repository = ReviewErrorRepository(connection)
            error = repository.create_candidate(
                session.id,
                ReviewErrorDraft(
                    error_type=error_type,
                    summary=summary,
                    confidence=0.8,
                ),
                created_at,
            )
            if status == "edited":
                error = repository.apply_user_edit(
                    error.id,
                    ReviewErrorEdit(
                        error_type=error_type,
                        summary=summary,
                    ),
                    created_at,
                )
            elif status != "candidate":
                error = repository.update_user_status(
                    error.id,
                    status,
                    created_at,
                )
    return error.id


def _imported_statement() -> ImportedProblemStatement:
    """Build one cleaned synthetic statement for Streamlit import tests."""
    return ImportedProblemStatement(
        contest_id=1,
        problem_index="A",
        source_url="https://codeforces.com/contest/1/problem/A",
        title="Synthetic Sum",
        statement_text=(
            "Synthetic Sum\n\nAdd two integers.\n\n"
            "Input\n1 <= a, b <= 10\n\nOutput\nTheir sum."
        ),
        constraints_text="1 <= a, b <= 10",
        input_text="Two integers a and b.",
        output_text="Their sum.",
    )


def test_handle_sync_shows_saved_submission_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A successful sync gives the user a concise, actionable summary."""
    def fake_get(
        _client: httpx.Client, url: str, **_kwargs: object
    ) -> httpx.Response:
        if url == "user.info":
            result = [{"handle": "tourist", "rating": 3858, "maxRating": 4009}]
        elif url == "user.status":
            result = [
                {
                    "id": 101,
                    "creationTimeSeconds": 1_700_000_000,
                    "problem": {
                        "contestId": 1,
                        "index": "A",
                        "name": "Theatre Square",
                        "rating": 1000,
                        "tags": ["math"],
                    },
                    "verdict": "OK",
                }
            ]
        else:
            raise AssertionError(f"unexpected endpoint: {url}")
        return httpx.Response(200, json={"status": "OK", "result": result})

    monkeypatch.setattr(CodeforcesClient, "_wait_for_request_slot", lambda _self: None)
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    app = _start_app(monkeypatch, tmp_path)

    app.text_input[0].set_value("tourist")
    app.button[0].click().run(timeout=10)

    assert not app.exception
    assert any("已获取 1 条提交，新增保存 1 条" in item.value for item in app.success)
    assert any("下一步可在数据看板查看训练统计" in item.value for item in app.info)


def test_dashboard_formats_mixed_problem_ratings_as_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rated and unrated submissions use one Arrow-safe display type."""

    def fake_get(
        _client: httpx.Client,
        url: str,
        **_kwargs: object,
    ) -> httpx.Response:
        if url == "user.info":
            result = [{"handle": "mixed_rating_user", "rating": 1200}]
        elif url == "user.status":
            result = [
                {
                    "id": 101,
                    "creationTimeSeconds": 1_700_000_001,
                    "problem": {
                        "contestId": 1,
                        "index": "A",
                        "name": "Rated problem",
                        "rating": 1000,
                    },
                    "verdict": "OK",
                },
                {
                    "id": 102,
                    "creationTimeSeconds": 1_700_000_002,
                    "problem": {
                        "contestId": 2,
                        "index": "A",
                        "name": "Unrated problem",
                    },
                    "verdict": "WRONG_ANSWER",
                },
            ]
        else:
            raise AssertionError(f"unexpected endpoint: {url}")
        return httpx.Response(200, json={"status": "OK", "result": result})

    monkeypatch.setattr(CodeforcesClient, "_wait_for_request_slot", lambda _self: None)
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    app = _start_app(monkeypatch, tmp_path)

    app.text_input[0].set_value("mixed_rating_user")
    app.button[0].click().run(timeout=10)

    recent_submissions = next(
        table.value
        for table in app.dataframe
        if list(table.value.columns) == ["题目", "名称", "结果", "难度"]
    )
    assert recent_submissions["难度"].tolist() == ["未标", "1000"]
    assert all(
        isinstance(value, str)
        for value in recent_submissions["难度"]
    )
    assert all(
        "Serialization of dataframe to Arrow table was unsuccessful"
        not in record.getMessage()
        for record in caplog.records
    )


def test_handle_sync_displays_network_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A recoverable Codeforces error is shown without a Streamlit traceback."""
    def fail_user_info(_client: CodeforcesClient, _handle: str) -> None:
        raise CodeforcesTransportError("无法连接 Codeforces，请检查网络后重试。")

    monkeypatch.setattr(CodeforcesClient, "get_user_info", fail_user_info)
    app = _start_app(monkeypatch, tmp_path)

    app.text_input[0].set_value("tourist")
    app.button[0].click().run()

    assert not app.exception
    assert any("无法连接 Codeforces" in item.value for item in app.error)
    assert any("下一步" in item.value for item in app.error)


@pytest.mark.parametrize(
    ("page", "expected_action"),
    [
        ("app_pages/dashboard.py", "侧边栏"),
        ("app_pages/review.py", "侧边栏"),
        ("app_pages/error_profile.py", "侧边栏"),
        ("app_pages/training.py", "侧边栏"),
    ],
)
def test_primary_empty_states_explain_the_next_action(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    page: str,
    expected_action: str,
) -> None:
    """Every page explains how a new user can leave its initial empty state."""
    app = _start_app(monkeypatch, tmp_path, page=page)

    assert not app.exception
    assert any(
        "下一步" in item.value and expected_action in item.value
        for item in app.info
    )


def test_authenticated_handle_sync_passes_credentials_and_saves_own_source(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The page wires local CF credentials without rendering them back."""
    def fake_get(
        _client: httpx.Client,
        url: str,
        **kwargs: object,
    ) -> httpx.Response:
        params = kwargs.get("params")
        assert isinstance(params, dict)
        if url == "user.info":
            result = [{"handle": "practice_user"}]
        elif url == "user.status":
            assert params["apiKey"] == "fake-cf-key"
            assert params["includeSources"] == "true"
            assert isinstance(params["apiSig"], str)
            result = [
                {
                    "id": 101,
                    "creationTimeSeconds": 1_700_000_000,
                    "problem": {
                        "contestId": 1,
                        "index": "A",
                        "name": "Theatre Square",
                    },
                    "author": {"members": [{"handle": "practice_user"}]},
                    "verdict": "WRONG_ANSWER",
                    "sourceBase64": base64.b64encode(
                        b"int answer = 0;"
                    ).decode("ascii"),
                }
            ]
        else:
            raise AssertionError(f"unexpected endpoint: {url}")
        return httpx.Response(200, json={"status": "OK", "result": result})

    monkeypatch.setattr(CodeforcesClient, "_wait_for_request_slot", lambda _self: None)
    monkeypatch.setattr(httpx.Client, "get", fake_get)
    app = _start_app(monkeypatch, tmp_path, codeforces_authenticated=True)

    app.text_input[0].set_value("practice_user")
    app.button[0].click().run(timeout=10)

    assert not app.exception
    assert any("保存 1 条本人源码" in item.value for item in app.info)
    all_visible_text = " ".join(
        item.value
        for element_type in (app.markdown, app.caption, app.info, app.success)
        for item in element_type
    )
    assert "fake-cf-key" not in all_visible_text
    assert "fake-cf-secret" not in all_visible_text
    with connect_database(tmp_path / "app.db") as connection:
        row = connection.execute(
            "SELECT source_code FROM submissions WHERE submission_id = 101"
        ).fetchone()
    assert row["source_code"] == "int answer = 0;"


def test_handle_sync_rejects_an_empty_handle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An empty Handle is rejected with a user-facing input message."""
    app = _start_app(monkeypatch, tmp_path)

    app.button[0].click().run()

    assert not app.exception
    assert any("Handle 不能为空" in item.value for item in app.error)


def test_review_page_imports_public_statement_into_editable_preview(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A cleaned import is previewed and copied into editable form widgets."""
    _insert_profile(tmp_path / "app.db")
    monkeypatch.setattr(
        ReviewProblemImportService,
        "import_from_url",
        lambda _service, _url: _imported_statement(),
    )
    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")

    import_input = next(
        item for item in app.text_input if item.label == "Codeforces 题目链接"
    )
    import_input.set_value("https://codeforces.com/contest/1/problem/A")
    next(button for button in app.button if button.label == "导入并预览").click()
    app.run(timeout=10)

    assert not app.exception
    assert any("题面预览：Codeforces 1A" in item.value for item in app.subheader)
    assert next(
        item for item in app.text_input if item.label == "题目编号或链接"
    ).value == "Codeforces 1A"
    assert next(item for item in app.text_area if item.label == "题面").value.startswith(
        "Synthetic Sum"
    )
    assert next(
        item for item in app.text_area if item.label == "数据范围"
    ).value == "1 <= a, b <= 10"
    assert any("我已核对导入" in item.label for item in app.checkbox)


def test_review_page_requires_import_confirmation_before_creating_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Imported text remains a preview until the user explicitly confirms it."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    monkeypatch.setattr(
        ReviewProblemImportService,
        "import_from_url",
        lambda _service, _url: _imported_statement(),
    )

    def fake_complete(
        _client: DeepSeekClient,
        prompt: object,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        return DeepSeekCallResult(
            model=f"fake-{model_tier}",
            prompt_version=prompt.prompt_version,
            raw_output=json.dumps(
                {
                    "response": "先核对输入含义：输入包含几个整数？",
                },
                ensure_ascii=False,
            ),
            input_summary={"message_count": 2},
            latency_ms=5,
        )

    monkeypatch.setattr(DeepSeekClient, "complete", fake_complete)
    app = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    next(
        item for item in app.text_input if item.label == "Codeforces 题目链接"
    ).set_value("https://codeforces.com/contest/1/problem/A")
    next(button for button in app.button if button.label == "导入并预览").click()
    app.run(timeout=10)

    next(item for item in app.text_area if item.label == "我的思路").set_value(
        "我准备直接相加。"
    )
    next(
        item for item in app.text_area if item.label == "C++ 代码或关键片段"
    ).set_value("int answer = a + b;")
    next(
        item for item in app.checkbox if item.label.startswith("我确认这不是")
    ).check()
    next(button for button in app.button if button.label == "开始复盘").click()
    app.run(timeout=10)

    assert any("请先核对并确认导入内容" in item.value for item in app.error)
    with connect_database(database_path) as connection:
        assert ReviewSessionRepository(connection).get_latest_active(profile_id) is None

    next(
        item for item in app.checkbox if item.label.startswith("我已核对导入")
    ).check()
    next(button for button in app.button if button.label == "开始复盘").click()
    app.run(timeout=10)

    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get_latest_active(profile_id)
    assert session is not None
    assert session.problem_ref == "Codeforces 1A"
    assert session.statement_text.startswith("Synthetic Sum")
    assert session.constraints_text == "1 <= a, b <= 10"


def test_review_page_import_failure_keeps_manual_input_available(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A safe import rejection explains fallback without breaking the form."""
    _insert_profile(tmp_path / "app.db")

    def reject_import(
        _service: ReviewProblemImportService,
        _url: str,
    ) -> ImportedProblemStatement:
        raise ReviewProblemImportError("该比赛尚未结束。")

    monkeypatch.setattr(
        ReviewProblemImportService,
        "import_from_url",
        reject_import,
    )
    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")
    next(
        item for item in app.text_input if item.label == "Codeforces 题目链接"
    ).set_value("https://codeforces.com/contest/1/problem/A")
    next(button for button in app.button if button.label == "导入并预览").click()
    app.run(timeout=10)

    assert not app.exception
    assert any("手动输入仍可继续使用" in item.value for item in app.error)
    assert any(item.label == "题面" for item in app.text_area)
    assert any(item.label == "数据范围" for item in app.text_area)


def test_today_training_links_all_three_recommendation_types(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Each available daily task renders the exact deterministic CF link."""
    _insert_daily_plan(tmp_path / "app.db")

    app = _start_app(monkeypatch, tmp_path, page="app_pages/training.py")

    assert not app.exception
    link_buttons = app.get("link_button")
    assert [(button.label, button.url) for button in link_buttons] == [
        ("打开 Codeforces", "https://codeforces.com/contest/1/problem/A"),
        ("打开 Codeforces", "https://codeforces.com/contest/2/problem/B1"),
        ("打开 Codeforces", "https://codeforces.com/contest/3/problem/C"),
    ]


def test_today_training_omits_link_when_saved_problem_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A plan whose problem was removed never renders a broken navigation link."""
    _insert_daily_plan(tmp_path / "app.db", remove_problem=True)

    app = _start_app(monkeypatch, tmp_path, page="app_pages/training.py")

    assert not app.exception
    assert app.get("link_button") == []
    assert any("题目已不可用" in item.value for item in app.markdown)


def test_today_training_status_failure_is_actionable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A failed status update stays on the page and tells the user what to do."""
    _insert_daily_plan(tmp_path / "app.db")

    def fail_update(
        _service: DashboardService,
        _item_id: int,
        _status: str,
    ) -> None:
        raise DashboardServiceError("更新训练状态失败，请重试。")

    monkeypatch.setattr(
        DashboardService,
        "update_daily_plan_status",
        fail_update,
    )
    app = _start_app(monkeypatch, tmp_path, page="app_pages/training.py")
    next(button for button in app.button if button.label == "完成").click()
    app.run()

    assert not app.exception
    assert any(
        "更新训练状态失败" in item.value and "下一步" in item.value
        for item in app.error
    )


def test_feedback_upgrade_full_review_flow_from_source_to_confirmed_diagnosis(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The integrated feedback flow reaches confirmed memory through the UI."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    _insert_source_submission(database_path, profile_id)
    monkeypatch.setattr(
        ReviewProblemImportService,
        "import_from_url",
        lambda _service, _url: _imported_statement(),
    )
    requested_tiers: list[str] = []
    prompt_contexts: list[str] = []

    def fake_complete(
        _client: DeepSeekClient,
        prompt: object,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        requested_tiers.append(model_tier)
        prompt_contexts.append(prompt.user_context)
        if '"primary_error"' in prompt.user_context:
            raw_output = json.dumps(
                {
                    "summary": "初始化值与题意要求不一致。",
                    "primary_error": "初始化错误",
                    "secondary_errors": [],
                    "confidence": 0.82,
                    "evidence": [
                        {"line": 1, "reason": "answer 被固定初始化为 0"}
                    ],
                    "reflection_questions": ["初值应该由哪条题意决定？"],
                    "next_action": "用最小输入和一般输入分别检查初值。",
                },
                ensure_ascii=False,
            )
        else:
            raw_output = json.dumps(
                {
                    "response": (
                        "我看到两个可以一起检查的方向：初始化和边界。\n\n"
                        "1. answer 为什么从 0 开始？\n"
                        "2. 最小输入时这个初值仍符合题意吗？\n\n"
                        "伪代码：先从题意确定初值，再处理其余输入。"
                    )
                },
                ensure_ascii=False,
            )
        return DeepSeekCallResult(
            model=f"fake-{model_tier}",
            prompt_version=prompt.prompt_version,
            raw_output=raw_output,
            input_summary={"message_count": 2},
            latency_ms=1,
        )

    monkeypatch.setattr(DeepSeekClient, "complete", fake_complete)
    app = _start_app(
        monkeypatch,
        tmp_path,
        deepseek_enabled=True,
        codeforces_authenticated=True,
        page="app_pages/review.py",
    )

    source_picker = next(
        item
        for item in app.selectbox
        if item.label == "从本人 Codeforces 提交预填（可选）"
    )
    source_picker.select(101).run()
    import_input = next(
        item for item in app.text_input if item.label == "Codeforces 题目链接"
    )
    assert import_input.value == "https://codeforces.com/contest/1/problem/A"
    next(button for button in app.button if button.label == "导入并预览").click()
    app.run(timeout=10)

    assert next(
        item for item in app.text_area if item.label == "C++ 代码或关键片段"
    ).value == "int answer = 0;"
    assert next(item for item in app.text_area if item.label == "题面").value.startswith(
        "Synthetic Sum"
    )
    next(item for item in app.text_area if item.label == "我的思路").set_value(
        "我准备用一个变量累计答案。"
    )
    app.segmented_control[0].select("deep_diagnosis")
    app.segmented_control[1].select("deep")
    next(
        item for item in app.checkbox if item.label.startswith("我确认这不是")
    ).check()
    next(
        item for item in app.checkbox if item.label.startswith("我已核对导入")
    ).check()
    next(button for button in app.button if button.label == "开始复盘").click()
    app.run(timeout=10)

    assert not app.exception
    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get_latest_active(profile_id)
        assert session is not None
        messages = ReviewMessageRepository(connection).list_for_session(session.id)
    assert [message.role for message in messages] == ["assistant"]
    assert session.problem_ref == "Codeforces 1A"
    assert session.source_code == "int answer = 0;"
    assert session.learning_pace == "deep_diagnosis"
    assert session.thinking_mode == "deep"
    assert messages[0].structured_data == {
        "response": messages[0].content,
    }
    assert "两个可以一起检查的方向" in messages[0].content
    assert "answer 为什么从 0 开始？" in messages[0].content
    assert "最小输入时这个初值仍符合题意吗？" in messages[0].content
    assert "伪代码" in messages[0].content
    assert requested_tiers == ["pro"]
    assert "Synthetic Sum" in prompt_contexts[0]
    assert "int answer = 0;" in prompt_contexts[0]
    assert any(
        "模型调用耗时" in item.value
        for item in app.caption
    )
    assert any(
        "深度思考最多等待 5 分钟" in item.value
        and "不展示模型原始内部思维链" in item.value
        for item in app.caption
    )

    refreshed = _start_app(
        monkeypatch,
        tmp_path,
        deepseek_enabled=True,
        codeforces_authenticated=True,
        page="app_pages/review.py",
    )
    assert not refreshed.exception
    assert any(button.label == "我卡住了" for button in refreshed.button)
    assert any(
        "两个可以一起检查的方向" in item.value
        for item in refreshed.markdown
    )

    next(
        button for button in refreshed.button if button.label == "结束并生成错因"
    ).click()
    refreshed.run()
    with connect_database(database_path) as connection:
        assert ReviewSessionRepository(connection).get_latest_active(profile_id) is None
        completed = ReviewSessionRepository(connection).get(session.id)
        candidates = ReviewErrorRepository(connection).list_for_session(session.id)
    assert completed is not None
    assert completed.status == "completed"
    assert len(candidates) == 1
    assert candidates[0].user_status == "candidate"
    assert requested_tiers == ["pro", "pro"]

    assert any(button.label == "诊断准确" for button in refreshed.button)
    next(
        button for button in refreshed.button if button.label == "诊断准确"
    ).click()
    refreshed.run()

    with connect_database(database_path) as connection:
        confirmed = ReviewErrorRepository(connection).get(candidates[0].id)
        active_errors = ReviewErrorRepository(connection).list_active_for_profile(
            profile_id
        )
    assert confirmed is not None
    assert confirmed.user_status == "confirmed"
    assert active_errors == (confirmed,)


def test_review_page_rejects_live_contest_without_confirmation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """AI review cannot start until the user confirms the contest is over."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    app = _start_app(
        monkeypatch,
        tmp_path,
        deepseek_enabled=True,
        page="app_pages/review.py",
    )
    _fill_review_form(app)

    next(button for button in app.button if button.label == "开始复盘").click()
    app.run()

    assert not app.exception
    assert any("比赛已经结束" in item.value for item in app.error)
    with connect_database(database_path) as connection:
        assert ReviewSessionRepository(connection).get_latest_active(profile_id) is None


def test_review_pace_and_thinking_mode_restore_independently(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The UI restores both choices while only thinking controls model routing."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    requested_tiers: list[str] = []

    def fake_complete(
        _client: DeepSeekClient,
        prompt: object,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        requested_tiers.append(model_tier)
        raw_output = json.dumps(
            {
                "response": "先检查最小输入：n=1 时会发生什么？",
            },
            ensure_ascii=False,
        )
        return DeepSeekCallResult(
            model=f"fake-{model_tier}",
            prompt_version=prompt.prompt_version,
            raw_output=raw_output,
            input_summary={"message_count": 2},
            latency_ms=1,
        )

    monkeypatch.setattr(DeepSeekClient, "complete", fake_complete)
    app = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    assert app.segmented_control[0].value == "guided"
    assert app.segmented_control[1].value == "fast"

    _fill_review_form(app)
    app.segmented_control[0].select("deep_diagnosis")
    app.segmented_control[1].select("deep")
    app.checkbox[0].check()
    next(button for button in app.button if button.label == "开始复盘").click()
    app.run(timeout=10)

    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get_latest_active(profile_id)
        preference = connection.execute(
            """
            SELECT value_json FROM user_preferences
            WHERE profile_id = ? AND key = 'default_thinking_mode'
            """,
            (profile_id,),
        ).fetchone()
    assert session is not None
    assert session.learning_pace == "deep_diagnosis"
    assert session.thinking_mode == "deep"
    assert json.loads(preference[0]) == "deep"
    assert requested_tiers == ["pro"]

    refreshed = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    assert refreshed.segmented_control[0].value == "deep_diagnosis"
    assert refreshed.segmented_control[1].value == "deep"
    refreshed.segmented_control[0].select("fast_locate").run()

    with connect_database(database_path) as connection:
        switched = ReviewSessionRepository(connection).get(session.id)
    assert switched is not None
    assert switched.learning_pace == "fast_locate"
    assert switched.thinking_mode == "deep"

    refreshed = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    refreshed.segmented_control[1].select("fast").run()
    with connect_database(database_path) as connection:
        switched = ReviewSessionRepository(connection).get(session.id)
    assert switched is not None
    assert switched.learning_pace == "fast_locate"
    assert switched.thinking_mode == "fast"

    next(
        button for button in refreshed.button if button.label == "再提示一点"
    ).click()
    refreshed.run(timeout=10)

    assert requested_tiers == ["pro", "fast"]
    restored = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    assert restored.segmented_control[0].value == "fast_locate"
    assert restored.segmented_control[1].value == "fast"


def test_review_page_displays_saved_final_response_without_raw_reasoning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The conversation renders only the saved final response field."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)
    response = "这是通过最小安全校验后保存的最终回复。"
    hidden_reasoning = "这段原始思维链不应出现在页面。"
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="synthetic-safe-summary",
                    statement_text="只处理一组数字。",
                    constraints_text="1 <= n <= 10",
                    source_code="print(n)",
                    initial_approach="直接输出。",
                ),
                created_at,
            )
            ReviewMessageRepository(connection).create(
                session.id,
                ReviewMessageDraft(
                    role="assistant",
                    content=response,
                    structured_data={
                        "response": response,
                        "reasoning_content": hidden_reasoning,
                    },
                ),
                created_at,
            )

    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")

    assert not app.exception
    assert any(response in item.value for item in app.markdown)
    assert all(hidden_reasoning not in item.value for item in app.markdown)


def test_review_form_prefills_an_authenticated_local_submission(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Selecting an own-source row fills problem, verdict, and editable code."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    _insert_source_submission(database_path, profile_id)

    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")
    source_picker = next(
        item
        for item in app.selectbox
        if item.label == "从本人 Codeforces 提交预填（可选）"
    )
    source_picker.select(101).run()

    assert not app.exception
    problem_input = next(
        item for item in app.text_input if item.label == "题目编号或链接"
    )
    code_input = next(
        item for item in app.text_area if item.label == "C++ 代码或关键片段"
    )
    verdict_input = next(
        item for item in app.selectbox if item.label == "当前状态或 verdict"
    )
    assert problem_input.value == "Codeforces 1A"
    assert code_input.value == "int answer = 0;"
    assert verdict_input.value == "WRONG_ANSWER"


def test_failed_answer_call_keeps_answer_and_offers_retry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """After an interrupted-style provider failure, the saved answer is reusable."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    call_count = 0

    def fake_complete(
        _client: DeepSeekClient,
        prompt: object,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise DeepSeekTimeoutError("synthetic stop-like timeout")
        return DeepSeekCallResult(
            model=f"fake-{model_tier}",
            prompt_version=prompt.prompt_version,
            raw_output=json.dumps(
                {
                    "response": "继续检查当前判断：最小输入时会发生什么？",
                },
                ensure_ascii=False,
            ),
            input_summary={"message_count": 2},
            latency_ms=5,
        )

    monkeypatch.setattr(DeepSeekClient, "complete", fake_complete)
    app = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    _fill_review_form(app)
    app.checkbox[0].check()
    next(button for button in app.button if button.label == "开始复盘").click()
    app.run(timeout=10)

    # Refresh after the form-to-conversation rerun so AppTest does not retain
    # widget handles for the form that has intentionally disappeared.
    app = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    app.chat_input[0].set_value("这个回答必须先保存。")
    app.run(timeout=10)

    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get_latest_active(profile_id)
        assert session is not None
        messages = ReviewMessageRepository(connection).list_for_session(session.id)
    assert messages[-1].role == "user"
    assert messages[-1].content == "这个回答必须先保存。"

    refreshed = _start_app(monkeypatch, tmp_path, deepseek_enabled=True, page="app_pages/review.py")
    assert any(button.label == "重试本轮" for button in refreshed.button)
    assert any(button.label == "直接结束" for button in refreshed.button)
    assert len(refreshed.chat_input) == 1
    next(button for button in refreshed.button if button.label == "重试本轮").click()
    refreshed.run(timeout=10)

    with connect_database(database_path) as connection:
        messages_after_retry = ReviewMessageRepository(connection).list_for_session(
            session.id
        )
    assert [message.role for message in messages_after_retry] == [
        "assistant",
        "user",
        "assistant",
    ]
    assert sum(
        message.content == "这个回答必须先保存。"
        for message in messages_after_retry
    ) == 1
    assert call_count == 3


def test_review_can_end_without_model_or_candidate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A saved local session can always close without calling DeepSeek."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 23, 6, tzinfo=timezone.utc)
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="Codeforces 1A",
                    statement_text="synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="int answer = 0;",
                    initial_approach="synthetic approach",
                ),
                created_at,
            )

    app = _start_app(monkeypatch, tmp_path, deepseek_enabled=False, page="app_pages/review.py")
    direct_end = next(
        button for button in app.button if button.label == "直接结束"
    )
    assert not direct_end.disabled

    direct_end.click()
    app.run()

    with connect_database(database_path) as connection:
        completed = ReviewSessionRepository(connection).get(session.id)
        candidates = ReviewErrorRepository(connection).list_for_session(session.id)
    assert completed is not None
    assert completed.status == "completed"
    assert candidates == ()
    assert any("未生成候选错因" in item.value for item in app.success)


def test_error_profile_page_shows_only_user_approved_sources(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The profile page excludes candidate/rejected model conclusions."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)
    confirmed_id = _insert_review_error(
        database_path,
        profile_id,
        problem_ref="Codeforces 1A",
        error_type="边界条件",
        summary="用户确认的边界问题",
        status="confirmed",
        created_at=created_at,
    )
    edited_id = _insert_review_error(
        database_path,
        profile_id,
        problem_ref="Codeforces 4A",
        error_type="算法选择错误",
        summary="用户修正后的算法问题",
        status="edited",
        created_at=created_at,
    )
    candidate_id = _insert_review_error(
        database_path,
        profile_id,
        problem_ref="candidate source",
        error_type="下标错误",
        summary="未确认的模型结论",
        status="candidate",
        created_at=created_at,
    )
    rejected_id = _insert_review_error(
        database_path,
        profile_id,
        problem_ref="rejected source",
        error_type="初始化错误",
        summary="已否定的模型结论",
        status="rejected",
        created_at=created_at,
    )

    app = _start_app(monkeypatch, tmp_path, page="app_pages/error_profile.py")

    assert not app.exception
    metrics = {metric.label: str(metric.value) for metric in app.metric}
    assert metrics["已确认错因"] == "2"
    profile_tables = [
        table.value
        for table in app.dataframe
        if "错误类型" in table.value.columns
    ]
    assert profile_tables
    displayed_types = {
        error_type
        for table in profile_tables
        for error_type in table["错误类型"].tolist()
    }
    assert displayed_types == {"边界条件", "算法选择错误"}

    source_labels = [
        expander.label
        for expander in app.expander
        if expander.label.startswith("来源记录")
    ]
    assert any(f"#{confirmed_id}" in label for label in source_labels)
    assert any(f"#{edited_id}" in label for label in source_labels)
    assert all(f"#{candidate_id}" not in label for label in source_labels)
    assert all(f"#{rejected_id}" not in label for label in source_labels)
    assert any("用户已确认" in label for label in source_labels)
    assert any("用户已修正" in label for label in source_labels)


def test_error_profile_page_has_an_explanatory_empty_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A profile without confirmed diagnoses avoids false conclusions."""
    database_path = tmp_path / "app.db"
    _insert_profile(database_path)

    app = _start_app(monkeypatch, tmp_path, page="app_pages/error_profile.py")

    assert not app.exception
    assert any(
        "还没有已确认的错因" in item.value and "下一步" in item.value
        for item in app.info
    )


def test_review_materials_collapse_for_full_width_conversation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The materials panel collapses so the Tutor conversation takes full width."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="Codeforces 1A",
                    statement_text="synthetic statement text",
                    constraints_text="1 <= n <= 10",
                    source_code="synthetic line",
                    initial_approach="synthetic approach",
                ),
                created_at,
            )
            ReviewMessageRepository(connection).create(
                session.id,
                ReviewMessageDraft(
                    role="assistant",
                    content="先检查最小输入。",
                ),
                created_at,
            )

    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")

    assert not app.exception
    assert any(
        "synthetic statement text" in item.value for item in app.markdown
    )

    next(button for button in app.button if button.label == "收起材料").click()
    app.run()

    assert not app.exception
    assert all(
        "synthetic statement text" not in item.value for item in app.markdown
    )
    assert any("Codeforces 1A" in item.value for item in app.caption)
    assert any("先检查最小输入。" in item.value for item in app.markdown)

    next(button for button in app.button if button.label == "展开材料").click()
    app.run()

    assert not app.exception
    assert any(
        "synthetic statement text" in item.value for item in app.markdown
    )


def test_review_conversation_renders_user_and_assistant_messages(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """User replies and Tutor answers both render in the conversation view."""
    database_path = tmp_path / "app.db"
    profile_id = _insert_profile(database_path)
    created_at = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="Codeforces 1A",
                    statement_text="synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="synthetic line",
                    initial_approach="synthetic approach",
                ),
                created_at,
            )
            messages = ReviewMessageRepository(connection)
            messages.create(
                session.id,
                ReviewMessageDraft(
                    role="assistant",
                    content="先检查最小输入会发生什么。",
                ),
                created_at,
            )
            messages.create(
                session.id,
                ReviewMessageDraft(
                    role="user",
                    content="n=1 时循环不会执行。",
                ),
                created_at,
            )

    app = _start_app(monkeypatch, tmp_path, page="app_pages/review.py")

    assert not app.exception
    assert any(
        "先检查最小输入会发生什么。" in item.value for item in app.markdown
    )
    assert any("n=1 时循环不会执行。" in item.value for item in app.markdown)
