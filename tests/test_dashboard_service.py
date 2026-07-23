"""Tests for the dashboard service that connects saved facts to Streamlit."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from algolens.dashboard_service import DashboardService, DashboardServiceError
from algolens.database import ProblemRepository, connect_database, initialize_database
from algolens.models import CodeforcesProblem, CodeforcesProblemset

PLAN_DATE = date(2026, 7, 22)
NOW = datetime(2026, 7, 22, 12, tzinfo=timezone.utc)


def _problem(
    contest_id: int, index: str, *, rating: int, tags: list[str]
) -> CodeforcesProblem:
    """Build a compact Codeforces problem fixture."""
    return CodeforcesProblem(
        contestId=contest_id,
        index=index,
        name=f"Problem {contest_id}{index}",
        rating=rating,
        tags=tags,
    )


def _problemset() -> CodeforcesProblemset:
    """Return enough cached problems for all three daily-plan task types."""
    problems = [
        _problem(1, "A", rating=1000, tags=["math"]),
        _problem(2, "A", rating=1050, tags=["math"]),
        _problem(3, "A", rating=1100, tags=["math"]),
        _problem(4, "A", rating=1150, tags=["math"]),
        _problem(5, "A", rating=1250, tags=["graphs"]),
    ]
    return CodeforcesProblemset(
        problems=problems,
        problemStatistics=[
            {"contestId": problem.contest_id, "index": problem.index, "solvedCount": 1}
            for problem in problems
        ],
    )


def _seed_dashboard_data(database_path: Path) -> None:
    """Store one profile, cached problems, and objective submission history."""
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        profile_id = int(
            connection.execute(
                """
                INSERT INTO profiles (
                    cf_handle, current_rating, last_synced_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "tourist",
                    1100,
                    "2026-07-22T10:00:00Z",
                    "2026-07-22T10:00:00Z",
                    "2026-07-22T10:00:00Z",
                ),
            ).lastrowid
        )
        repository = ProblemRepository(connection)
        problem_ids = [
            repository.upsert(problem, NOW) for problem in _problemset().problems
        ]
        connection.executemany(
            """
            INSERT INTO submissions (
                submission_id, profile_id, problem_id, verdict, submitted_at, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    101,
                    profile_id,
                    problem_ids[0],
                    "WRONG_ANSWER",
                    "2026-07-20T10:00:00Z",
                    "2026-07-22T10:00:00Z",
                ),
                (
                    102,
                    profile_id,
                    problem_ids[1],
                    "WRONG_ANSWER",
                    "2026-07-20T11:00:00Z",
                    "2026-07-22T10:00:00Z",
                ),
                (
                    103,
                    profile_id,
                    problem_ids[2],
                    "OK",
                    "2026-07-20T12:00:00Z",
                    "2026-07-22T10:00:00Z",
                ),
            ],
        )


def test_dashboard_service_loads_statistics_focus_and_saved_plan(tmp_path: Path) -> None:
    """The service reads objective data and persists a three-item plan once."""
    database_path = tmp_path / "algolens.db"
    _seed_dashboard_data(database_path)
    service = DashboardService(database_path, now=lambda: NOW)

    before_plan = service.load_snapshot(PLAN_DATE)

    assert before_plan is not None
    assert before_plan.profile.cf_handle == "tourist"
    assert before_plan.profile.current_rating == 1100
    assert before_plan.statistics.solved_problem_count == 1
    assert [
        (item.contest_id, item.problem_index)
        for item in before_plan.training_focus.pending_problems
    ] == [(2, "A"), (1, "A")]
    assert [item.tag for item in before_plan.training_focus.weak_tags] == ["math"]
    assert before_plan.daily_plan_items == ()

    plan = service.generate_daily_plan(PLAN_DATE, _problemset())
    after_plan = service.load_snapshot(PLAN_DATE)

    assert [item.task_type for item in plan.items] == ["upsolve", "weak_tag", "stretch"]
    assert after_plan is not None
    assert [item.task_type for item in after_plan.daily_plan_items] == [
        "upsolve",
        "weak_tag",
        "stretch",
    ]
    assert all(item.status == "pending" for item in after_plan.daily_plan_items)


def test_dashboard_service_updates_only_supported_plan_statuses(tmp_path: Path) -> None:
    """Completion state is saved safely and invalid state changes are rejected."""
    database_path = tmp_path / "algolens.db"
    _seed_dashboard_data(database_path)
    service = DashboardService(database_path, now=lambda: NOW)
    service.generate_daily_plan(PLAN_DATE, _problemset())
    snapshot = service.load_snapshot(PLAN_DATE)

    assert snapshot is not None
    item_id = snapshot.daily_plan_items[0].id
    service.update_daily_plan_status(item_id, "completed")
    updated_snapshot = service.load_snapshot(PLAN_DATE)

    assert updated_snapshot is not None
    assert updated_snapshot.daily_plan_items[0].status == "completed"
    assert updated_snapshot.daily_plan_items[0].completed_at == NOW
    with pytest.raises(ValueError, match="status"):
        service.update_daily_plan_status(item_id, "started")
    with pytest.raises(DashboardServiceError, match="更新训练状态失败"):
        service.update_daily_plan_status(999, "skipped")
