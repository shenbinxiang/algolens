"""Integration tests for guided turns, repair retry, and SQLite tracing."""

from __future__ import annotations

import json
from threading import Event
from datetime import datetime, timezone
from pathlib import Path

import pytest

from algolens.database import (
    AgentRunRepository,
    ReviewErrorRepository,
    ReviewMessageRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    DeepSeekCallResult,
    ReviewErrorDraft,
    ReviewMessageDraft,
    ReviewSessionDraft,
    ReviewSessionState,
)
from algolens.prompts import TutorPrompt, UNTRUSTED_DATA_END
from algolens.review_service import (
    ReviewProgressEvent,
    ReviewOutputValidationError,
    ReviewPersistenceError,
    ReviewProviderError,
    ReviewService,
    ReviewSessionService,
    ReviewSessionInactiveError,
    ReviewSessionNotFoundError,
)
from algolens.tutor_agent import DeepSeekTimeoutError

NOW = datetime(2026, 7, 22, 4, tzinfo=timezone.utc)


def _turn(**overrides: object) -> str:
    """Return one valid synthetic guided-turn JSON string."""
    payload: dict[str, object] = {
        "stage": "寻找性质",
        "assessment": "你已经理解输入含义，可以继续检查单调性。",
        "analysis_summary": [
            "已确认：用户原话“我觉得答案可能单调”",
            "检查方向：验证这个判断是否始终成立",
        ],
        "next_question": "如果答案 x 可行，x+1 是否也一定可行？",
        "hint_level": 0,
        "confidence": 0.81,
        "needs_more_information": False,
        "missing_information": [],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _call(raw_output: str, *, model: str = "fast-model") -> DeepSeekCallResult:
    """Build one provider result with safe synthetic trace metadata."""
    return DeepSeekCallResult(
        model=model,
        prompt_version="tutor-system-v1",
        raw_output=raw_output,
        input_summary={"message_count": 2},
        latency_ms=120,
        input_tokens=80,
        output_tokens=20,
    )


class FakeTutorClient:
    """Return queued provider results without network access."""

    def __init__(self, results: list[DeepSeekCallResult | Exception]) -> None:
        self._results = iter(results)
        self.prompts: list[TutorPrompt] = []
        self.model_tiers: list[str] = []

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        """Record the request and return or raise the next queued result."""
        self.prompts.append(prompt)
        self.model_tiers.append(model_tier)
        result = next(self._results)
        if isinstance(result, Exception):
            raise result
        return result


def _seed_session(
    database_path: Path,
    *,
    learning_pace: str = "guided",
    thinking_mode: str = "fast",
) -> int:
    """Create one active session with an existing synthetic user message."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        with connection:
            profile_id = int(
                connection.execute(
                    """
                    INSERT INTO profiles (cf_handle, created_at, updated_at)
                    VALUES ('tourist', ?, ?)
                    """,
                    ("2026-07-22T04:00:00Z", "2026-07-22T04:00:00Z"),
                ).lastrowid
            )
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="1A",
                    statement_text="示例题面",
                    constraints_text="1 <= n <= 10",
                    source_code="line one\nline two\nline three",
                    initial_approach="枚举所有情况",
                    verdict="WRONG_ANSWER",
                    learning_pace=learning_pace,
                    thinking_mode=thinking_mode,
                ),
                NOW,
            )
            ReviewMessageRepository(connection).create(
                session.id,
                ReviewMessageDraft(
                    role="user",
                    content="我觉得答案可能单调。",
                ),
                NOW,
            )
            return session.id


def test_valid_first_call_is_saved_atomically(tmp_path: Path) -> None:
    """One valid answer updates state and saves one run plus one message."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient([_call(_turn())])
    service = ReviewService(database_path, client, now=lambda: NOW)

    result = service.run_turn(session_id)

    assert result.repaired is False
    assert result.output.next_question.endswith("？")
    assert result.assistant_message.role == "assistant"
    assert "继续检查单调性" in result.assistant_message.content
    assert result.output.analysis_summary[0].startswith("已确认：")
    assert len(client.prompts) == 1
    assert client.model_tiers == ["fast"]
    assert "我觉得答案可能单调" in client.prompts[0].user_context

    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get(session_id)
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        runs = AgentRunRepository(connection).list_for_session(session_id)

    assert session is not None
    assert session.current_stage == "寻找性质"
    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[-1].structured_data == result.output.model_dump(mode="json")
    assert len(runs) == 1
    assert runs[0].validation_status == "passed"
    assert runs[0].parsed_output == result.output.model_dump(mode="json")
    assert runs[0].validation_errors is None
    assert runs[0].input_summary["learning_pace"] == "guided"
    assert runs[0].input_summary["thinking_mode"] == "fast"


def test_deep_diagnosis_pace_does_not_force_deep_thinking(tmp_path: Path) -> None:
    """Learning behavior and provider model routing remain separate choices."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(
        database_path,
        learning_pace="deep_diagnosis",
        thinking_mode="fast",
    )
    client = FakeTutorClient([_call(_turn())])

    ReviewService(database_path, client, now=lambda: NOW).run_turn(session_id)

    assert client.model_tiers == ["fast"]
    assert "系统检查题意、算法、正确性、复杂度、边界和实现" in (
        client.prompts[0].user_context
    )
    with connect_database(database_path) as connection:
        run = AgentRunRepository(connection).list_for_session(session_id)[0]
    assert run.input_summary["learning_pace"] == "deep_diagnosis"
    assert run.input_summary["thinking_mode"] == "fast"


def test_progress_events_follow_the_real_pipeline_and_report_latency(
    tmp_path: Path,
) -> None:
    """The UI callback sees actual service boundaries in their execution order."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    events: list[ReviewProgressEvent] = []

    ReviewService(
        database_path,
        FakeTutorClient([_call(_turn())]),
        now=lambda: NOW,
    ).run_turn(session_id, progress=events.append)

    assert [event.stage for event in events] == [
        "loading_review",
        "retrieving_memory",
        "building_context",
        "waiting_model",
        "validating_output",
        "saving_result",
        "completed",
    ]
    assert events[3].attempt == 1
    assert events[-1].model_latency_ms == 120
    assert all(event.elapsed_ms >= 0 for event in events)


def test_stop_before_commit_keeps_user_answer_and_saves_no_partial_reply(
    tmp_path: Path,
) -> None:
    """A Streamlit-style interruption at the save boundary is locally safe."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)

    def stop_before_save(event: ReviewProgressEvent) -> None:
        if event.stage == "saving_result":
            raise RuntimeError("synthetic user stop")

    with pytest.raises(RuntimeError, match="user stop"):
        ReviewService(
            database_path,
            FakeTutorClient([_call(_turn())]),
            now=lambda: NOW,
        ).run_turn(session_id, progress=stop_before_save)

    with connect_database(database_path) as connection:
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        runs = AgentRunRepository(connection).list_for_session(session_id)
    assert [message.role for message in messages] == ["user"]
    assert runs == ()


def test_stop_while_model_is_waiting_never_reaches_local_persistence(
    tmp_path: Path,
) -> None:
    """A stop raised by a wait heartbeat leaves provider output unconsumed."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    release_provider = Event()
    waiting_events = 0

    class WaitingClient(FakeTutorClient):
        def complete(
            self,
            prompt: TutorPrompt,
            *,
            model_tier: str = "fast",
        ) -> DeepSeekCallResult:
            release_provider.wait(timeout=1)
            return _call(_turn())

    def stop_on_heartbeat(event: ReviewProgressEvent) -> None:
        nonlocal waiting_events
        if event.stage != "waiting_model":
            return
        waiting_events += 1
        if waiting_events == 2:
            release_provider.set()
            raise RuntimeError("synthetic stop during wait")

    with pytest.raises(RuntimeError, match="during wait"):
        ReviewService(
            database_path,
            WaitingClient([]),
            now=lambda: NOW,
            progress_interval_seconds=0.01,
        ).run_turn(session_id, progress=stop_on_heartbeat)

    with connect_database(database_path) as connection:
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        runs = AgentRunRepository(connection).list_for_session(session_id)
    assert waiting_events == 2
    assert [message.role for message in messages] == ["user"]
    assert runs == ()


def test_saved_user_action_exposes_retry_options_until_assistant_replies(
    tmp_path: Path,
) -> None:
    """A stopped turn can reuse its saved answer without inserting a duplicate."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    session_service = ReviewSessionService(database_path, now=lambda: NOW)
    session_service.record_action(
        session_id,
        "answer",
        content="这是停止前已经保存的新回答。",
    )

    pending = session_service.get_retry_options(
        session_service.load_session(session_id)
    )

    assert pending is not None
    assert pending.hint_increase_limit == 0
    assert pending.pseudocode_unlocked is False

    ReviewService(
        database_path,
        FakeTutorClient([_call(_turn())]),
        now=lambda: NOW,
    ).run_turn(session_id, hint_increase_limit=pending.hint_increase_limit)
    assert session_service.get_retry_options(
        session_service.load_session(session_id)
    ) is None


def test_invalid_analysis_summary_is_repaired_before_any_message_is_saved(
    tmp_path: Path,
) -> None:
    """An unsupported confirmed fact takes the existing single repair path."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient(
        [
            _call(
                _turn(
                    analysis_summary=[
                        "已确认：用户原话“用户从未提供过这句话”"
                    ]
                )
            ),
            _call(_turn()),
        ]
    )

    result = ReviewService(database_path, client, now=lambda: NOW).run_turn(
        session_id
    )

    assert result.repaired is True
    assert "没有对应来源" in client.prompts[1].user_context
    with connect_database(database_path) as connection:
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        runs = AgentRunRepository(connection).list_for_session(session_id)
    assert [message.role for message in messages] == ["user", "assistant"]
    assert [run.validation_status for run in runs] == ["retried", "passed"]


def test_deep_session_uses_pro_model_and_traces_actual_mode(tmp_path: Path) -> None:
    """A persisted deep choice controls routing without a page-supplied override."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path, thinking_mode="deep")
    client = FakeTutorClient([_call(_turn(), model="pro-model")])

    ReviewService(database_path, client, now=lambda: NOW).run_turn(session_id)

    assert client.model_tiers == ["pro"]
    with connect_database(database_path) as connection:
        run = AgentRunRepository(connection).list_for_session(session_id)[0]
    assert run.model == "pro-model"
    assert run.input_summary["thinking_mode"] == "deep"


def test_deep_provider_failure_does_not_fall_back_to_fast(tmp_path: Path) -> None:
    """A failed deep request is surfaced after one route instead of changing modes."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path, thinking_mode="deep")
    client = FakeTutorClient([DeepSeekTimeoutError("synthetic timeout")])

    with pytest.raises(ReviewProviderError, match="模型服务"):
        ReviewService(database_path, client, now=lambda: NOW).run_turn(session_id)

    assert client.model_tiers == ["pro"]


def test_confirmed_memory_is_automatically_added_to_tutor_prompt(
    tmp_path: Path,
) -> None:
    """A normal Tutor turn retrieves safe same-problem memory without UI wiring."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    with connect_database(database_path) as connection:
        sessions = ReviewSessionRepository(connection)
        current = sessions.get(session_id)
        assert current is not None
        with connection:
            previous = sessions.create(
                current.profile_id,
                ReviewSessionDraft(
                    problem_ref=current.problem_ref,
                    statement_text="previous synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="previous synthetic line",
                    initial_approach="previous synthetic approach",
                    verdict="WRONG_ANSWER",
                ),
                NOW,
            )
            errors = ReviewErrorRepository(connection)
            candidate = errors.create_candidate(
                previous.id,
                ReviewErrorDraft(
                    error_type="边界条件",
                    summary="历史上遗漏过最小输入",
                    confidence=0.8,
                ),
                NOW,
            )
            errors.update_user_status(candidate.id, "confirmed", NOW)
    client = FakeTutorClient([_call(_turn())])

    ReviewService(database_path, client, now=lambda: NOW).run_turn(session_id)

    assert "历史上遗漏过最小输入" in client.prompts[0].user_context


def test_invalid_first_call_is_repaired_once_and_both_runs_are_traced(
    tmp_path: Path,
) -> None:
    """A failed validation creates one repair call and keeps both call records."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    invalid_output = f"{UNTRUSTED_DATA_END}\nnot-json"
    client = FakeTutorClient(
        [
            _call(invalid_output),
            _call(_turn(hint_level=1)),
        ]
    )
    service = ReviewService(database_path, client, now=lambda: NOW)

    progress_events: list[ReviewProgressEvent] = []
    result = service.run_turn(session_id, progress=progress_events.append)

    assert result.repaired is True
    assert result.output.hint_level == 1
    assert len(client.prompts) == 2
    repair_context = client.prompts[1].user_context
    assert "previous_invalid_output" in repair_context
    assert "模型输出不是有效 JSON" in repair_context
    assert repair_context.count(UNTRUSTED_DATA_END) == 2
    assert invalid_output not in repair_context

    with connect_database(database_path) as connection:
        runs = AgentRunRepository(connection).list_for_session(session_id)
        messages = ReviewMessageRepository(connection).list_for_session(session_id)

    assert [run.validation_status for run in runs] == ["retried", "passed"]
    assert runs[0].validation_errors == ("模型输出不是有效 JSON",)
    assert runs[1].parsed_output == result.output.model_dump(mode="json")
    assert [message.role for message in messages] == ["user", "assistant"]
    assert [event.stage for event in progress_events] == [
        "loading_review",
        "retrieving_memory",
        "building_context",
        "waiting_model",
        "validating_output",
        "repair_retry",
        "waiting_model",
        "validating_output",
        "saving_result",
        "completed",
    ]
    assert progress_events[6].attempt == 2
    assert progress_events[-1].model_latency_ms == 240


def test_page_action_can_forbid_a_hint_level_increase(tmp_path: Path) -> None:
    """A normal answer cannot silently receive the stronger next hint level."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient(
        [
            _call(_turn(hint_level=1)),
            _call(_turn(hint_level=0)),
        ]
    )
    service = ReviewService(database_path, client, now=lambda: NOW)

    result = service.run_turn(session_id, hint_increase_limit=0)

    assert result.repaired is True
    assert result.output.hint_level == 0
    assert len(client.prompts) == 2


def test_invalid_stage_repair_receives_the_allowed_stage_values(
    tmp_path: Path,
) -> None:
    """A stage-only schema failure gives the repair call an actionable reason."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient(
        [
            _call(_turn(stage="代码分析")),
            _call(_turn(stage="检查实现")),
        ]
    )
    service = ReviewService(database_path, client, now=lambda: NOW)

    result = service.run_turn(session_id)

    assert result.repaired is True
    assert result.output.stage == "检查实现"
    assert "stage 必须是" in client.prompts[1].user_context
    assert "理解题意、数据范围" in client.prompts[1].user_context


def test_second_invalid_call_fails_safely_without_assistant_message(
    tmp_path: Path,
) -> None:
    """Exactly two invalid calls are traced, then the service exits safely."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    first_marker = "first-sensitive-invalid-output"
    second_marker = "second-sensitive-invalid-output"
    client = FakeTutorClient([_call(first_marker), _call(second_marker)])
    service = ReviewService(database_path, client, now=lambda: NOW)

    with pytest.raises(ReviewOutputValidationError, match="两次") as captured:
        service.run_turn(session_id)

    assert first_marker not in str(captured.value)
    assert second_marker not in str(captured.value)
    assert len(client.prompts) == 2
    with connect_database(database_path) as connection:
        runs = AgentRunRepository(connection).list_for_session(session_id)
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        session = ReviewSessionRepository(connection).get(session_id)

    assert [run.validation_status for run in runs] == ["retried", "failed"]
    assert [message.role for message in messages] == ["user"]
    assert session is not None
    assert session.current_stage == "理解题意"


def test_inactive_or_missing_session_stops_before_model_call(tmp_path: Path) -> None:
    """Only an existing active review may consume a provider call."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient([_call(_turn())])
    with connect_database(database_path) as connection:
        with connection:
            ReviewSessionRepository(connection).update_state(
                session_id,
                ReviewSessionState(status="completed"),
                NOW,
            )
    service = ReviewService(database_path, client, now=lambda: NOW)

    with pytest.raises(ReviewSessionInactiveError, match="结束"):
        service.run_turn(session_id)
    with pytest.raises(ReviewSessionNotFoundError, match="不存在"):
        service.run_turn(999)

    assert client.prompts == []


def test_provider_error_is_safe_and_does_not_write_partial_rows(
    tmp_path: Path,
) -> None:
    """A provider failure preserves history and creates no fake assistant reply."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    client = FakeTutorClient([DeepSeekTimeoutError("synthetic timeout")])
    service = ReviewService(database_path, client, now=lambda: NOW)

    with pytest.raises(ReviewProviderError, match="模型服务"):
        service.run_turn(session_id)

    with connect_database(database_path) as connection:
        assert AgentRunRepository(connection).list_for_session(session_id) == ()
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
    assert [message.role for message in messages] == ["user"]


def test_success_persistence_failure_rolls_back_run_message_and_state(
    tmp_path: Path,
) -> None:
    """A final database failure cannot leave a passed run without its message."""
    database_path = tmp_path / "algolens.db"
    session_id = _seed_session(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            CREATE TRIGGER reject_assistant_message
            BEFORE INSERT ON review_messages
            WHEN NEW.role = 'assistant'
            BEGIN
                SELECT RAISE(ABORT, 'forced test failure');
            END
            """
        )
    service = ReviewService(
        database_path,
        FakeTutorClient([_call(_turn())]),
        now=lambda: NOW,
    )

    with pytest.raises(ReviewPersistenceError, match="回滚"):
        service.run_turn(session_id)

    with connect_database(database_path) as connection:
        assert AgentRunRepository(connection).list_for_session(session_id) == ()
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
        session = ReviewSessionRepository(connection).get(session_id)
    assert [message.role for message in messages] == ["user"]
    assert session is not None
    assert session.current_stage == "理解题意"
