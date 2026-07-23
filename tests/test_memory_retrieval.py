"""Tests for deterministic, confirmation-aware long-term memory retrieval."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from algolens.database import (
    ReviewErrorRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.memory_service import (
    RECENT_ERROR_TYPE_LIMIT,
    SAME_PROBLEM_LIMIT,
    SAME_TAG_LIMIT,
    TOTAL_MEMORY_LIMIT,
    MemoryService,
)
from algolens.models import ReviewErrorDraft, ReviewSessionDraft
from algolens.prompts import (
    UNTRUSTED_DATA_END,
    UNTRUSTED_DATA_START,
    build_tutor_prompt,
)

NOW = datetime(2026, 7, 22, 10, tzinfo=timezone.utc)


def _insert_profile(database_path: Path) -> int:
    """Create one synthetic local profile for retrieval tests."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        with connection:
            return int(
                connection.execute(
                    """
                    INSERT INTO profiles (cf_handle, created_at, updated_at)
                    VALUES ('memory_user', ?, ?)
                    """,
                    ("2026-07-22T10:00:00Z", "2026-07-22T10:00:00Z"),
                ).lastrowid
            )


def _insert_problem(
    database_path: Path,
    contest_id: int,
    problem_index: str,
    tags: tuple[str, ...],
) -> int:
    """Insert a normalized synthetic problem and return its local ID."""
    with connect_database(database_path) as connection:
        with connection:
            return int(
                connection.execute(
                    """
                    INSERT INTO problems (
                        contest_id, problem_index, name, tags_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        contest_id,
                        problem_index,
                        f"Problem {contest_id}{problem_index}",
                        json.dumps(tags),
                        "2026-07-22T10:00:00Z",
                    ),
                ).lastrowid
            )


def _insert_session(
    database_path: Path,
    profile_id: int,
    *,
    problem_id: int | None,
    problem_ref: str,
    created_at: datetime,
) -> int:
    """Create a review session with no real problem statement or source code."""
    with connect_database(database_path) as connection:
        with connection:
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_id=problem_id,
                    problem_ref=problem_ref,
                    statement_text="synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="synthetic line",
                    initial_approach="synthetic approach",
                    verdict="WRONG_ANSWER",
                ),
                created_at,
            )
    return session.id


def _insert_error(
    database_path: Path,
    session_id: int,
    *,
    status: str,
    error_type: str,
    summary: str,
    created_at: datetime,
) -> int:
    """Create one diagnosis and move it to the requested user-controlled state."""
    with connect_database(database_path) as connection:
        repository = ReviewErrorRepository(connection)
        with connection:
            error = repository.create_candidate(
                session_id,
                ReviewErrorDraft(
                    error_type=error_type,
                    summary=summary,
                    confidence=0.8,
                ),
                created_at,
            )
            if status != "candidate":
                error = repository.update_user_status(
                    error.id,
                    status,
                    created_at,
                )
    return error.id


def _seed_history(
    database_path: Path,
    profile_id: int,
    *,
    problem_id: int,
    problem_ref: str,
    tags: tuple[str, ...],
    status: str,
    error_type: str,
    summary: str,
    age_days: int,
) -> int:
    """Create one historical review and diagnosis with a separate problem."""
    historical_problem_id = problem_id
    if problem_id <= 0:
        historical_problem_id = _insert_problem(
            database_path,
            10_000 + abs(problem_id),
            "A",
            tags,
        )
    timestamp = NOW - timedelta(days=age_days)
    session_id = _insert_session(
        database_path,
        profile_id,
        problem_id=historical_problem_id,
        problem_ref=problem_ref,
        created_at=timestamp,
    )
    return _insert_error(
        database_path,
        session_id,
        status=status,
        error_type=error_type,
        summary=summary,
        created_at=timestamp,
    )


def _prompt_payload(user_context: str) -> dict[str, object]:
    """Decode the untrusted JSON payload from one Tutor prompt."""
    before_end, separator, _ = user_context.rpartition(UNTRUSTED_DATA_END)
    assert separator
    _, separator, payload = before_end.partition(UNTRUSTED_DATA_START)
    assert separator
    return json.loads(payload.strip())


def test_retrieval_prioritizes_same_problem_tags_and_recent_error_types(
    tmp_path: Path,
) -> None:
    """The deterministic 2/3/3 priority order never exceeds eight summaries."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    current_problem_id = _insert_problem(database_path, 100, "A", ("math", "greedy"))
    current_session_id = _insert_session(
        database_path,
        profile_id,
        problem_id=current_problem_id,
        problem_ref="100A",
        created_at=NOW,
    )

    _seed_history(
        database_path,
        profile_id,
        problem_id=current_problem_id,
        problem_ref="100A",
        tags=("math", "greedy"),
        status="confirmed",
        error_type="边界条件",
        summary="same-problem-new",
        age_days=1,
    )
    _seed_history(
        database_path,
        profile_id,
        problem_id=current_problem_id,
        problem_ref="100A",
        tags=("math", "greedy"),
        status="edited",
        error_type="下标错误",
        summary="same-problem-old-but-prioritized",
        age_days=45,
    )

    for age_days in (2, 3, 4, 5):
        _seed_history(
            database_path,
            profile_id,
            problem_id=-age_days,
            problem_ref=f"tag-{age_days}",
            tags=("math",),
            status="confirmed",
            error_type="普通实现错误",
            summary=f"same-tag-{age_days}",
            age_days=age_days,
        )

    recent_types = (
        ("初始化错误", 3),
        ("时间复杂度", 2),
        ("读题错误", 1),
    )
    unique_problem = 100
    for error_type, occurrence_count in recent_types:
        for offset in range(occurrence_count):
            unique_problem += 1
            _seed_history(
                database_path,
                profile_id,
                problem_id=-unique_problem,
                problem_ref=f"recent-{unique_problem}",
                tags=("trees",),
                status="confirmed",
                error_type=error_type,
                summary=f"recent-{error_type}-{offset}",
                age_days=6 + offset,
            )

    _seed_history(
        database_path,
        profile_id,
        problem_id=-999,
        problem_ref="too-old",
        tags=("graphs",),
        status="confirmed",
        error_type="整型溢出",
        summary="outside-30-day-window",
        age_days=31,
    )

    result = MemoryService(
        database_path,
        now=lambda: NOW,
    ).retrieve_relevant_memories(current_session_id)

    assert SAME_PROBLEM_LIMIT == 2
    assert SAME_TAG_LIMIT == 3
    assert RECENT_ERROR_TYPE_LIMIT == 3
    assert TOTAL_MEMORY_LIMIT == 8
    assert len(result.memories) == 8
    assert [item.relevance for item in result.memories] == [
        "same_problem",
        "same_problem",
        "same_tag",
        "same_tag",
        "same_tag",
        "recent_error_type",
        "recent_error_type",
        "recent_error_type",
    ]
    summaries = [item.summary for item in result.memories]
    assert "same-problem-old-but-prioritized" in summaries
    assert "same-tag-5" not in summaries
    assert "outside-30-day-window" not in summaries
    assert [item.occurrence_count for item in result.memories[-3:]] == [3, 2, 1]


def test_candidate_and_rejected_errors_never_reach_prompt(
    tmp_path: Path,
) -> None:
    """Even exact problem matches require confirmed or edited user status."""
    database_path = tmp_path / "algolens.db"
    profile_id = _insert_profile(database_path)
    current_session_id = _insert_session(
        database_path,
        profile_id,
        problem_id=None,
        problem_ref=" Codeforces 99A ",
        created_at=NOW,
    )
    for status, marker in (
        ("candidate", "candidate-must-not-appear"),
        ("rejected", "rejected-must-not-appear"),
        ("confirmed", "confirmed-memory"),
        ("edited", "edited-memory"),
    ):
        session_id = _insert_session(
            database_path,
            profile_id,
            problem_id=None,
            problem_ref="codeforces 99a",
            created_at=NOW - timedelta(days=1),
        )
        _insert_error(
            database_path,
            session_id,
            status=status,
            error_type="边界条件",
            summary=marker,
            created_at=NOW - timedelta(days=1),
        )

    service = MemoryService(database_path, now=lambda: NOW)
    result = service.retrieve_relevant_memories(current_session_id)
    with connect_database(database_path) as connection:
        current_session = ReviewSessionRepository(connection).get(current_session_id)
    assert current_session is not None
    prompt = build_tutor_prompt(
        current_session,
        (),
        memory_summaries=result.to_prompt_summaries(),
    )
    prompt_memories = _prompt_payload(prompt.user_context)[
        "confirmed_memory_summaries"
    ]

    assert len(result.memories) == 2
    assert all(item.relevance == "same_problem" for item in result.memories)
    serialized = json.dumps(prompt_memories, ensure_ascii=False)
    assert "confirmed-memory" in serialized
    assert "edited-memory" in serialized
    assert "candidate-must-not-appear" not in serialized
    assert "rejected-must-not-appear" not in serialized
