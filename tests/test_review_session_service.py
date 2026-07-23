"""Tests for persisted review-page state and deterministic UI actions."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from algolens.database import (
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import ReviewSessionDraft, ReviewSessionState
from algolens.review_service import (
    ReviewActionError,
    ReviewPersistenceError,
    ReviewSessionService,
)

NOW = datetime(2026, 7, 22, 6, tzinfo=timezone.utc)


def _insert_profile(database_path: Path) -> int:
    """Insert one synthetic profile required by the review foreign key."""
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


def _draft() -> ReviewSessionDraft:
    """Return safe synthetic review input that is never executed."""
    return ReviewSessionDraft(
        problem_ref="1A",
        statement_text="给定 n，求一个示例结果。",
        constraints_text="1 <= n <= 10",
        source_code="int answer = n;",
        initial_approach="我准备直接计算。",
        verdict="WRONG_ANSWER",
    )


def test_created_session_and_messages_restore_from_a_new_service(
    tmp_path: Path,
) -> None:
    """A refresh restores the latest active session from SQLite, not memory."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)

    created = ReviewSessionService(
        database_path, now=lambda: NOW
    ).create_session(profile_id, _draft())
    restored = ReviewSessionService(
        database_path, now=lambda: NOW
    ).load_latest_active(profile_id)

    assert restored is not None
    assert restored == created
    assert restored.messages == ()
    assert restored.pseudocode_unlocked is False
    assert restored.session.learning_pace == "guided"
    assert restored.session.thinking_mode == "fast"


def test_review_service_lists_only_local_submissions_with_source(
    tmp_path: Path,
) -> None:
    """Review prefill never offers anonymous metadata-only submissions."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    with connect_database(database_path) as connection:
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
        connection.executemany(
            """
            INSERT INTO submissions (
                submission_id, profile_id, problem_id, verdict, source_code,
                source_synced_at, submitted_at, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    100,
                    profile_id,
                    problem_id,
                    "WRONG_ANSWER",
                    "int answer = 0;",
                    "2026-07-22T06:00:00Z",
                    "2026-07-22T05:00:00Z",
                    "2026-07-22T06:00:00Z",
                ),
                (
                    99,
                    profile_id,
                    problem_id,
                    "OK",
                    None,
                    None,
                    "2026-07-22T04:00:00Z",
                    "2026-07-22T06:00:00Z",
                ),
            ),
        )

    sources = ReviewSessionService(database_path).list_source_submissions(profile_id)

    assert len(sources) == 1
    assert sources[0].submission_id == 100
    assert sources[0].problem_ref == "Codeforces 1A"
    assert sources[0].source_code == "int answer = 0;"


def test_learning_pace_and_thinking_mode_are_persisted_independently(
    tmp_path: Path,
) -> None:
    """Changing either choice keeps the other session setting unchanged."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)

    assert service.load_default_learning_pace(profile_id) == "guided"
    created = service.create_session(
        profile_id,
        _draft().model_copy(
            update={"learning_pace": "fast_locate", "thinking_mode": "deep"}
        ),
    )

    refreshed = ReviewSessionService(database_path, now=lambda: NOW)
    assert refreshed.load_default_learning_pace(profile_id) == "fast_locate"
    assert refreshed.load_session(created.session.id).session.learning_pace == (
        "fast_locate"
    )

    changed_pace = refreshed.update_learning_pace(
        created.session.id, "deep_diagnosis"
    )
    assert changed_pace.learning_pace == "deep_diagnosis"
    assert changed_pace.thinking_mode == "deep"

    changed_thinking = refreshed.update_thinking_mode(created.session.id, "fast")
    assert changed_thinking.learning_pace == "deep_diagnosis"
    assert changed_thinking.thinking_mode == "fast"
    assert refreshed.load_default_learning_pace(profile_id) == "deep_diagnosis"


def test_thinking_mode_preference_and_active_session_survive_refresh(
    tmp_path: Path,
) -> None:
    """The selected mode is saved both as session fact and next-session default."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)

    assert service.load_default_thinking_mode(profile_id) == "fast"
    created = service.create_session(
        profile_id,
        _draft().model_copy(update={"thinking_mode": "deep"}),
    )

    refreshed = ReviewSessionService(database_path, now=lambda: NOW)
    assert refreshed.load_default_thinking_mode(profile_id) == "deep"
    assert refreshed.load_session(created.session.id).session.thinking_mode == "deep"

    updated = refreshed.update_thinking_mode(created.session.id, "fast")

    assert updated.thinking_mode == "fast"
    assert refreshed.load_default_thinking_mode(profile_id) == "fast"
    assert refreshed.load_session(created.session.id).session.thinking_mode == "fast"


def test_corrupted_thinking_mode_preference_fails_safely(tmp_path: Path) -> None:
    """Invalid local preference JSON never silently changes the model route."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO user_preferences (profile_id, key, value_json, updated_at)
            VALUES (?, 'default_thinking_mode', '"unexpected"', ?)
            """,
            (profile_id, "2026-07-22T06:00:00Z"),
        )

    with pytest.raises(ReviewPersistenceError, match="偏好"):
        ReviewSessionService(database_path).load_default_thinking_mode(profile_id)


def test_corrupted_learning_pace_preference_fails_safely(tmp_path: Path) -> None:
    """Invalid local preference JSON cannot silently alter tutoring behavior."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO user_preferences (profile_id, key, value_json, updated_at)
            VALUES (?, 'default_learning_pace', '42', ?)
            """,
            (profile_id, "2026-07-22T06:00:00Z"),
        )

    with pytest.raises(ReviewPersistenceError, match="学习节奏偏好"):
        ReviewSessionService(database_path).load_default_learning_pace(profile_id)


def test_actions_enforce_hint_escalation_and_are_persisted(
    tmp_path: Path,
) -> None:
    """Each page action produces a traceable message and a bounded hint limit."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)
    session_id = service.create_session(profile_id, _draft()).session.id

    more_hint = service.record_action(session_id, "more_hint")
    different_angle = service.record_action(session_id, "different_angle")
    first_stuck = service.record_action(session_id, "stuck")
    second_stuck = service.record_action(session_id, "stuck")
    answer = service.record_action(
        session_id,
        "answer",
        content="  我认为可以检查最小输入。  ",
    )

    assert more_hint.hint_increase_limit == 1
    assert different_angle.hint_increase_limit == 0
    assert first_stuck.hint_increase_limit == 0
    assert first_stuck.session.stuck_count == 1
    assert second_stuck.hint_increase_limit == 1
    assert second_stuck.session.stuck_count == 2
    assert answer.hint_increase_limit == 0
    assert answer.session.stuck_count == 0
    assert answer.message.content == "我认为可以检查最小输入。"

    restored = service.load_session(session_id)
    assert [message.structured_data["action"] for message in restored.messages] == [
        "more_hint",
        "different_angle",
        "stuck",
        "stuck",
        "answer",
    ]


def test_pseudocode_requires_level_three_and_survives_refresh(
    tmp_path: Path,
) -> None:
    """The explicit pseudocode unlock is unavailable early and stored locally."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)
    session_id = service.create_session(profile_id, _draft()).session.id

    with pytest.raises(ReviewActionError, match="等级 3"):
        service.record_action(session_id, "unlock_pseudocode")

    with connect_database(database_path) as connection:
        with connection:
            ReviewSessionRepository(connection).update_state(
                session_id,
                ReviewSessionState(hint_level=3),
                NOW,
            )

    unlocked = service.record_action(session_id, "unlock_pseudocode")
    restored = ReviewSessionService(
        database_path, now=lambda: NOW
    ).load_session(session_id)

    assert unlocked.hint_increase_limit == 1
    assert unlocked.pseudocode_unlocked is True
    assert restored.pseudocode_unlocked is True


def test_completing_session_removes_it_from_active_restore(
    tmp_path: Path,
) -> None:
    """Ending a review is persisted without generating the T040 diagnosis yet."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)
    session_id = service.create_session(profile_id, _draft()).session.id

    completed = service.complete_session(session_id)

    assert completed.session.status == "completed"
    assert completed.messages[-1].role == "system_event"
    assert service.load_latest_active(profile_id) is None


def test_answer_rejects_empty_or_oversized_user_text(tmp_path: Path) -> None:
    """Chat input is validated before it reaches SQLite or the model."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    service = ReviewSessionService(database_path, now=lambda: NOW)
    session_id = service.create_session(profile_id, _draft()).session.id

    with pytest.raises(ReviewActionError, match="不能为空"):
        service.record_action(session_id, "answer", content="   ")
    with pytest.raises(ReviewActionError, match="5000"):
        service.record_action(session_id, "answer", content="x" * 5001)

    assert service.load_session(session_id).messages == ()
