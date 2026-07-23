"""Tests for persisted review sessions, messages, errors, and Agent runs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from algolens.database import (
    AgentRunRepository,
    DatabaseError,
    ReviewErrorRepository,
    ReviewMessageRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    AgentRunDraft,
    ReviewErrorDraft,
    ReviewMessageDraft,
    ReviewSessionDraft,
    ReviewSessionState,
)

NOW = datetime(2026, 7, 22, 12, tzinfo=timezone(timedelta(hours=8)))
UTC_NOW = datetime(2026, 7, 22, 4, tzinfo=timezone.utc)


def _insert_profile(database_path: Path) -> int:
    """Create the parent profile required by review sessions."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO profiles (cf_handle, created_at, updated_at)
            VALUES (?, ?, ?)
            """,
            ("tourist", "2026-07-22T00:00:00Z", "2026-07-22T00:00:00Z"),
        )
        return int(cursor.lastrowid)


def _session_draft(problem_ref: str = "1A") -> ReviewSessionDraft:
    """Build a complete, validated review input without real user code."""
    return ReviewSessionDraft(
        problem_ref=problem_ref,
        statement_text="示例题面",
        constraints_text="1 <= n <= 10",
        source_code="int main() { return 0; }",
        initial_approach="枚举所有情况",
        verdict="WRONG_ANSWER",
    )


def _create_session(database_path: Path, profile_id: int) -> int:
    """Persist one review session and return its generated ID."""
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id, _session_draft(), NOW
            )
        return session.id


def test_session_can_be_created_updated_and_restored_after_reconnect(
    tmp_path: Path,
) -> None:
    """The latest active session remains recoverable from a fresh connection."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)

    session_id = _create_session(database_path, profile_id)

    with connect_database(database_path) as connection:
        repository = ReviewSessionRepository(connection)
        restored = repository.get(session_id)
        latest = repository.get_latest_active(profile_id)

        assert restored is not None
        assert restored == latest
        assert restored.created_at == UTC_NOW
        assert restored.learning_pace == "guided"
        assert restored.thinking_mode == "fast"
        assert restored.current_stage == "理解题意"
        assert restored.hint_level == 0
        assert restored.stuck_count == 0
        assert restored.status == "active"

        with connection:
            updated = repository.update_state(
                session_id,
                ReviewSessionState(
                    current_stage="寻找性质",
                    hint_level=1,
                    stuck_count=2,
                    status="completed",
                ),
                NOW,
            )

        assert updated.current_stage == "寻找性质"
        assert updated.hint_level == 1
        assert updated.stuck_count == 2
        assert updated.status == "completed"
        assert repository.get_latest_active(profile_id) is None


def test_session_inputs_and_missing_updates_are_rejected(tmp_path: Path) -> None:
    """Invalid input is rejected before SQL or with a clear repository error."""
    database_path = tmp_path / "algolens.db"
    _insert_profile(database_path)

    with pytest.raises(ValidationError):
        ReviewSessionDraft(
            problem_ref="",
            statement_text="",
            constraints_text="",
            source_code="",
            initial_approach="",
        )

    with connect_database(database_path) as connection:
        with pytest.raises(DatabaseError, match="review session was not found"):
            ReviewSessionRepository(connection).update_state(
                999,
                ReviewSessionState(),
                NOW,
            )


def test_messages_are_restored_in_order_with_structured_data(tmp_path: Path) -> None:
    """Conversation history preserves order and optional validated JSON data."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    session_id = _create_session(database_path, profile_id)

    with connect_database(database_path) as connection:
        repository = ReviewMessageRepository(connection)
        with connection:
            repository.create(
                session_id,
                ReviewMessageDraft(role="user", content="我先检查边界。"),
                NOW,
            )
            assistant = repository.create(
                session_id,
                ReviewMessageDraft(
                    role="assistant",
                    content="最小输入时循环会执行吗？",
                    structured_data={"hint_level": 0, "needs_more_information": False},
                ),
                NOW,
            )

        messages = repository.list_for_session(session_id)

    assert [message.role for message in messages] == ["user", "assistant"]
    assert messages[1] == assistant
    assert messages[1].structured_data == {
        "hint_level": 0,
        "needs_more_information": False,
    }


def test_candidate_error_has_explicit_user_status_transitions(tmp_path: Path) -> None:
    """Agent diagnoses start as candidates and retain the user's final decision."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    session_id = _create_session(database_path, profile_id)

    with connect_database(database_path) as connection:
        repository = ReviewErrorRepository(connection)
        with connection:
            candidate = repository.create_candidate(
                session_id,
                ReviewErrorDraft(
                    error_type="边界条件",
                    summary="没有处理最小输入",
                    evidence=(
                        {"line": 1, "reason": "最小输入时主逻辑不执行"},
                    ),
                    confidence=0.82,
                ),
                NOW,
            )
        assert candidate.user_status == "candidate"
        assert candidate.confirmed_at is None

        with connection:
            confirmed = repository.update_user_status(
                candidate.id,
                "confirmed",
                NOW,
                user_note="诊断准确",
            )

        assert confirmed.user_status == "confirmed"
        assert confirmed.user_note == "诊断准确"
        assert confirmed.confirmed_at == UTC_NOW
        assert repository.list_for_session(session_id) == (confirmed,)


def test_review_error_type_and_confidence_are_validated() -> None:
    """Unknown error categories and impossible confidence values never reach SQLite."""
    with pytest.raises(ValidationError):
        ReviewErrorDraft(
            error_type="随便猜的错误",
            summary="无效",
            evidence=(),
            confidence=0.5,
        )
    with pytest.raises(ValidationError):
        ReviewErrorDraft(
            error_type="边界条件",
            summary="无效",
            evidence=(),
            confidence=1.1,
        )


def test_agent_run_can_be_created_queried_and_marked_after_validation(
    tmp_path: Path,
) -> None:
    """A model call keeps its trace data and later validation result."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    session_id = _create_session(database_path, profile_id)

    with connect_database(database_path) as connection:
        repository = AgentRunRepository(connection)
        with connection:
            run = repository.create(
                AgentRunDraft(
                    session_id=session_id,
                    model="deepseek-v4-flash",
                    prompt_version="tutor-system-v1",
                    input_summary={"message_count": 2, "has_source_code": True},
                    raw_output='{"hint_level": 0}',
                    latency_ms=120,
                    input_tokens=80,
                    output_tokens=20,
                ),
                NOW,
            )

        assert run.validation_status == "failed"
        assert run.input_summary["message_count"] == 2

        with connection:
            passed = repository.update_validation(
                run.id,
                "passed",
                parsed_output={"hint_level": 0, "next_question": "最小输入呢？"},
                validation_errors=None,
            )

        assert passed.validation_status == "passed"
        assert passed.parsed_output == {
            "hint_level": 0,
            "next_question": "最小输入呢？",
        }
        assert repository.list_for_session(session_id) == (passed,)


def test_corrupted_persisted_json_fails_safely(tmp_path: Path) -> None:
    """Malformed local rows raise a domain error instead of leaking raw JSON errors."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    session_id = _create_session(database_path, profile_id)

    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO review_messages (
                session_id, role, content, structured_json, created_at
            ) VALUES (?, 'assistant', '问题', ?, ?)
            """,
            (session_id, "not-json", "2026-07-22T04:00:00Z"),
        )

        with pytest.raises(DatabaseError, match="review message data is invalid"):
            ReviewMessageRepository(connection).list_for_session(session_id)


def test_repository_timestamps_require_timezone(tmp_path: Path) -> None:
    """Review records never silently interpret a timezone-naive clock."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)

    with connect_database(database_path) as connection:
        with pytest.raises(ValueError, match="timezone"):
            ReviewSessionRepository(connection).create(
                profile_id,
                _session_draft(),
                datetime(2026, 7, 22, 12),
            )
