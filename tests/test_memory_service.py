"""Integration tests for candidate diagnoses and user-controlled activation."""

from __future__ import annotations

import json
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
from algolens.memory_service import (
    MemoryFeedbackError,
    MemoryOutputValidationError,
    MemoryService,
)
from algolens.models import (
    DeepSeekCallResult,
    ReviewMessageDraft,
    ReviewSessionDraft,
)
from algolens.prompts import TutorPrompt

NOW = datetime(2026, 7, 22, 8, tzinfo=timezone.utc)


def _summary(**overrides: object) -> str:
    """Return one valid synthetic final-diagnosis JSON object."""
    payload: dict[str, object] = {
        "summary": "整体方向正确，但遗漏了最小输入。",
        "primary_error": "边界条件",
        "secondary_errors": [],
        "confidence": 0.82,
        "evidence": [{"line": 2, "reason": "最小输入时主体逻辑不执行"}],
        "reflection_questions": ["提交前可以怎样检查最小输入？"],
        "next_action": "手动模拟最小输入和相邻规模。",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _call(raw_output: str) -> DeepSeekCallResult:
    """Build one fake provider result without real credentials or network."""
    return DeepSeekCallResult(
        model="fake-fast-model",
        prompt_version="tutor-system-v1",
        raw_output=raw_output,
        input_summary={"message_count": 2},
        latency_ms=1,
    )


class FakeTutorClient:
    """Return queued model results and record prompts for assertions."""

    def __init__(self, results: list[DeepSeekCallResult]) -> None:
        self._results = iter(results)
        self.prompts: list[TutorPrompt] = []
        self.model_tiers: list[str] = []

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        """Return the next queued completion."""
        self.model_tiers.append(model_tier)
        self.prompts.append(prompt)
        return next(self._results)


def _seed_session(
    database_path: Path,
    *,
    learning_pace: str = "guided",
    thinking_mode: str = "fast",
) -> tuple[int, int]:
    """Create one active review with synthetic local-only input."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        with connection:
            profile_id = int(
                connection.execute(
                    """
                    INSERT INTO profiles (cf_handle, created_at, updated_at)
                    VALUES ('practice_user', ?, ?)
                    """,
                    ("2026-07-22T08:00:00Z", "2026-07-22T08:00:00Z"),
                ).lastrowid
            )
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="1A",
                    statement_text="示例题面",
                    constraints_text="1 <= n <= 10",
                    source_code="first line\nsecond line\nthird line",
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
                    content="我怀疑是最小输入没处理。",
                ),
                NOW,
            )
    return profile_id, session.id


def test_completed_review_creates_inactive_candidate_atomically(
    tmp_path: Path,
) -> None:
    """A valid diagnosis is traceable but inactive until the user confirms it."""
    database_path = tmp_path / "algolens.db"
    profile_id, session_id = _seed_session(database_path)
    client = FakeTutorClient([_call(_summary())])
    service = MemoryService(database_path, client, now=lambda: NOW)

    result = service.complete_review(session_id)

    assert result.repaired is False
    assert result.candidate.user_status == "candidate"
    assert result.candidate.error_type == "边界条件"
    assert result.session.status == "completed"
    assert "primary_error" in client.prompts[0].user_context
    assert service.load_latest_candidate(profile_id) == result.candidate
    assert service.list_active_errors(profile_id) == ()

    with connect_database(database_path) as connection:
        runs = AgentRunRepository(connection).list_for_session(session_id)
        messages = ReviewMessageRepository(connection).list_for_session(session_id)
    assert len(runs) == 1
    assert runs[0].validation_status == "passed"
    assert runs[0].input_summary["learning_pace"] == "guided"
    assert runs[0].input_summary["thinking_mode"] == "fast"
    assert runs[0].parsed_output == result.output.model_dump(mode="json")
    assert messages[-1].role == "system_event"
    assert messages[-1].structured_data == {
        "action": "complete",
        "candidate_error_id": result.candidate.id,
    }


def test_completion_accepts_common_reading_error_alias(
    tmp_path: Path,
) -> None:
    """The real DeepSeek synonym no longer traps an otherwise valid review."""
    database_path = tmp_path / "algolens.db"
    _, session_id = _seed_session(database_path)
    client = FakeTutorClient(
        [
            _call(
                _summary(
                    primary_error="题目理解错误",
                    secondary_errors=["算法设计错误"],
                )
            )
        ]
    )

    result = MemoryService(
        database_path,
        client,
        now=lambda: NOW,
    ).complete_review(session_id)

    assert result.repaired is False
    assert result.session.status == "completed"
    assert result.candidate.error_type == "读题错误"
    assert result.output.secondary_errors == ("算法选择错误",)
    assert len(client.prompts) == 1


def test_deep_review_completion_uses_pro_and_traces_mode(tmp_path: Path) -> None:
    """The final candidate diagnosis follows the session's persisted deep choice."""
    database_path = tmp_path / "algolens.db"
    _, session_id = _seed_session(database_path, thinking_mode="deep")
    client = FakeTutorClient([_call(_summary())])

    MemoryService(database_path, client, now=lambda: NOW).complete_review(session_id)

    assert client.model_tiers == ["pro"]
    with connect_database(database_path) as connection:
        run = AgentRunRepository(connection).list_for_session(session_id)[0]
    assert run.input_summary["thinking_mode"] == "deep"


def test_invalid_summary_is_repaired_once_before_candidate_creation(
    tmp_path: Path,
) -> None:
    """The same bounded repair rule applies to the end-of-review diagnosis."""
    database_path = tmp_path / "algolens.db"
    _, session_id = _seed_session(database_path)
    client = FakeTutorClient([_call("not-json"), _call(_summary())])
    service = MemoryService(database_path, client, now=lambda: NOW)

    result = service.complete_review(session_id)

    assert result.repaired is True
    assert len(client.prompts) == 2
    assert "previous_invalid_output" in client.prompts[1].user_context
    with connect_database(database_path) as connection:
        runs = AgentRunRepository(connection).list_for_session(session_id)
    assert [run.validation_status for run in runs] == ["retried", "passed"]


def test_two_invalid_summaries_leave_review_active_without_candidate(
    tmp_path: Path,
) -> None:
    """A failed diagnosis never completes the session or writes candidate memory."""
    database_path = tmp_path / "algolens.db"
    profile_id, session_id = _seed_session(database_path)
    client = FakeTutorClient([_call("bad-one"), _call("bad-two")])
    service = MemoryService(database_path, client, now=lambda: NOW)

    with pytest.raises(MemoryOutputValidationError, match="两次"):
        service.complete_review(session_id)

    with connect_database(database_path) as connection:
        session = ReviewSessionRepository(connection).get(session_id)
        candidates = ReviewErrorRepository(connection).list_for_session(session_id)
        runs = AgentRunRepository(connection).list_for_session(session_id)
    assert session is not None
    assert session.status == "active"
    assert candidates == ()
    assert [run.validation_status for run in runs] == ["retried", "failed"]
    assert service.load_latest_candidate(profile_id) is None


def test_confirm_reject_and_edit_control_active_memory(tmp_path: Path) -> None:
    """Only confirmed or user-edited diagnoses appear in the active profile."""
    database_path = tmp_path / "algolens.db"
    profile_id, session_id = _seed_session(database_path)
    service = MemoryService(
        database_path,
        FakeTutorClient([_call(_summary())]),
        now=lambda: NOW,
    )
    candidate = service.complete_review(session_id).candidate

    confirmed = service.confirm_candidate(candidate.id)

    assert confirmed.user_status == "confirmed"
    assert service.list_active_errors(profile_id) == (confirmed,)
    assert service.load_latest_candidate(profile_id) is None

    second_profile_id, second_session_id = _seed_session(tmp_path / "second.db")
    second_service = MemoryService(
        tmp_path / "second.db",
        FakeTutorClient([_call(_summary())]),
        now=lambda: NOW,
    )
    rejected_candidate = second_service.complete_review(second_session_id).candidate
    rejected = second_service.reject_candidate(
        rejected_candidate.id,
        user_note="实际不是这个原因",
    )
    assert rejected.user_status == "rejected"
    assert second_service.list_active_errors(second_profile_id) == ()

    third_profile_id, third_session_id = _seed_session(tmp_path / "third.db")
    third_service = MemoryService(
        tmp_path / "third.db",
        FakeTutorClient([_call(_summary())]),
        now=lambda: NOW,
    )
    edited_candidate = third_service.complete_review(third_session_id).candidate
    edited = third_service.edit_candidate(
        edited_candidate.id,
        error_type="下标错误",
        summary="真正问题是访问了越界下标。",
    )
    assert edited.user_status == "edited"
    assert edited.error_type == "下标错误"
    assert edited.summary == "真正问题是访问了越界下标。"
    assert third_service.list_active_errors(third_profile_id) == (edited,)

    with connect_database(tmp_path / "third.db") as connection:
        original_run = AgentRunRepository(connection).list_for_session(
            third_session_id
        )[0]
    assert original_run.parsed_output is not None
    assert original_run.parsed_output["primary_error"] == "边界条件"

    with pytest.raises(MemoryFeedbackError, match="已经处理"):
        third_service.reject_candidate(edited.id)
