"""Tests for deterministic daily training recommendations and persistence."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from algolens.database import (
    DailyPlanRepository,
    DatabaseError,
    ProblemRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    AnalyticsSubmission,
    CodeforcesProblem,
    CodeforcesProblemset,
    DailyPlanItem,
    DailyTrainingPlan,
    ProblemAttemptSummary,
    RecommendationProblem,
    TagWeaknessAssessment,
    TrainingFocusAnalysis,
)
from algolens.recommender import build_daily_training_plan

PLAN_DATE = date(2026, 7, 21)
CREATED_AT = datetime(2026, 7, 21, 12, tzinfo=timezone.utc)


def _problem(
    contest_id: int, index: str, *, rating: int, tags: list[str]
) -> CodeforcesProblem:
    """Build a concise Codeforces problem fixture."""
    return CodeforcesProblem(
        contestId=contest_id,
        index=index,
        name=f"Problem {contest_id}{index}",
        rating=rating,
        tags=tags,
    )


def _problemset() -> CodeforcesProblemset:
    """Build a cache-shaped problemset with distinct recommendation options."""
    problems = [
        _problem(1, "A", rating=1000, tags=["math"]),
        _problem(2, "A", rating=1100, tags=["greedy"]),
        _problem(3, "A", rating=1200, tags=["math"]),
        _problem(4, "A", rating=1250, tags=["graphs"]),
        _problem(5, "A", rating=900, tags=["implementation"]),
    ]
    return CodeforcesProblemset(
        problems=problems,
        problemStatistics=[
            {"contestId": problem.contest_id, "index": problem.index, "solvedCount": 1}
            for problem in problems
        ],
    )


def _submission(contest_id: int, index: str, verdict: str) -> AnalyticsSubmission:
    """Build one submission fixture for an existing problem."""
    return AnalyticsSubmission(
        submission_id=contest_id,
        contest_id=contest_id,
        problem_index=index,
        problem_name=f"Problem {contest_id}{index}",
        verdict=verdict,
        rating=1000,
        tags=("math",),
        submitted_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
    )


def _training_focus() -> TrainingFocusAnalysis:
    """Build one pending problem and one evidence-backed weak tag."""
    return TrainingFocusAnalysis(
        pending_problems=(
            ProblemAttemptSummary(
                contest_id=1,
                problem_index="A",
                problem_name="Problem 1A",
                rating=1000,
                tags=("math",),
                submission_count=2,
                wrong_answer_count=2,
                is_solved=False,
                latest_submitted_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
                reason="已尝试 2 次，但尚未 AC。",
            ),
        ),
        tag_assessments=(
            TagWeaknessAssessment(
                tag="math",
                attempted_problem_count=3,
                solved_problem_count=1,
                solve_rate=1 / 3,
                status="weak",
                reason="已尝试 3 道题，仅 AC 1 道，解题率 33%。",
            ),
        ),
    )


def test_daily_plan_has_three_distinct_explainable_task_types() -> None:
    """The normal plan chooses upsolve, weak-tag, and stretch tasks deterministically."""
    inputs = (
        _problemset(),
        [_submission(1, "A", "WRONG_ANSWER"), _submission(2, "A", "OK")],
        _training_focus(),
    )

    first = build_daily_training_plan(
        *inputs, current_rating=1100, plan_date=PLAN_DATE
    )
    second = build_daily_training_plan(
        *inputs, current_rating=1100, plan_date=PLAN_DATE
    )

    assert first == second
    assert [item.task_type for item in first.items] == ["upsolve", "weak_tag", "stretch"]
    assert [(item.problem.contest_id, item.problem.problem_index) for item in first.items] == [
        (1, "A"),
        (3, "A"),
        (4, "A"),
    ]
    assert len(
        {(item.problem.contest_id, item.problem.problem_index) for item in first.items}
    ) == 3
    assert "待补题" in first.items[0].reason
    assert "薄弱标签题" in first.items[1].reason
    assert "Stretch 题" in first.items[2].reason
    assert (2, "A") not in {
        (item.problem.contest_id, item.problem.problem_index) for item in first.items
    }


def test_daily_plan_problem_urls_are_deterministic_for_all_task_types() -> None:
    """Every recommendation type derives its CF URL from the problem identity."""
    plan = build_daily_training_plan(
        _problemset(),
        [_submission(1, "A", "WRONG_ANSWER"), _submission(2, "A", "OK")],
        _training_focus(),
        current_rating=1100,
        plan_date=PLAN_DATE,
    )

    assert {
        item.task_type: item.problem.codeforces_url for item in plan.items
    } == {
        "upsolve": "https://codeforces.com/contest/1/problem/A",
        "weak_tag": "https://codeforces.com/contest/3/problem/A",
        "stretch": "https://codeforces.com/contest/4/problem/A",
    }


def test_daily_plan_degrades_gracefully_without_candidates_or_rating() -> None:
    """Missing data produces actionable notices instead of solved filler problems."""
    plan = build_daily_training_plan(
        CodeforcesProblemset(problems=[], problemStatistics=[]),
        [],
        TrainingFocusAnalysis(),
        current_rating=None,
        plan_date=PLAN_DATE,
    )

    assert plan.items == ()
    assert len(plan.notices) == 3
    assert any("待补题" in notice for notice in plan.notices)
    assert any("薄弱标签题" in notice for notice in plan.notices)
    assert any("stretch" in notice for notice in plan.notices)


def test_daily_plan_repository_replaces_items_for_the_same_date(tmp_path: Path) -> None:
    """Generating again for one date does not leave duplicate daily-plan rows."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)
    first_problem = _problem(1, "A", rating=1000, tags=["math"])
    second_problem = _problem(2, "A", rating=1200, tags=["graphs"])
    with connect_database(database_path) as connection:
        profile_id = int(
            connection.execute(
                """
                INSERT INTO profiles (cf_handle, created_at, updated_at)
                VALUES ('tourist', '2026-07-21T00:00:00Z', '2026-07-21T00:00:00Z')
                """
            ).lastrowid
        )
        problems = ProblemRepository(connection)
        problems.upsert(first_problem, CREATED_AT)
        problems.upsert(second_problem, CREATED_AT)
        repository = DailyPlanRepository(connection)
        first_plan = DailyTrainingPlan(
            plan_date=PLAN_DATE,
            items=(
                DailyPlanItem(
                    task_type="upsolve",
                    problem=RecommendationProblem(
                        contest_id=1,
                        problem_index="A",
                        name="Problem 1A",
                        rating=1000,
                        tags=("math",),
                    ),
                    reason="待补题。",
                    score=50,
                ),
            ),
        )
        second_plan = DailyTrainingPlan(
            plan_date=PLAN_DATE,
            items=(
                DailyPlanItem(
                    task_type="stretch",
                    problem=RecommendationProblem(
                        contest_id=2,
                        problem_index="A",
                        name="Problem 2A",
                        rating=1200,
                        tags=("graphs",),
                    ),
                    reason="Stretch 题。",
                    score=65,
                ),
            ),
        )
        with connection:
            repository.replace(profile_id, first_plan, CREATED_AT)
        with connection:
            repository.replace(profile_id, second_plan, CREATED_AT)

        rows = connection.execute(
            "SELECT task_type, reason FROM daily_plans WHERE profile_id = ?",
            (profile_id,),
        ).fetchall()

    assert [(row["task_type"], row["reason"]) for row in rows] == [
        ("stretch", "Stretch 题。")
    ]


def test_daily_plan_repository_rolls_back_when_a_problem_is_missing(tmp_path: Path) -> None:
    """A bad plan reference cannot leave partially saved tasks for the day."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        profile_id = int(
            connection.execute(
                """
                INSERT INTO profiles (cf_handle, created_at, updated_at)
                VALUES ('tourist', '2026-07-21T00:00:00Z', '2026-07-21T00:00:00Z')
                """
            ).lastrowid
        )
        ProblemRepository(connection).upsert(
            _problem(1, "A", rating=1000, tags=["math"]), CREATED_AT
        )
        plan = DailyTrainingPlan(
            plan_date=PLAN_DATE,
            items=(
                DailyPlanItem(
                    task_type="upsolve",
                    problem=RecommendationProblem(
                        contest_id=1,
                        problem_index="A",
                        name="Problem 1A",
                    ),
                    reason="待补题。",
                    score=50,
                ),
                DailyPlanItem(
                    task_type="stretch",
                    problem=RecommendationProblem(
                        contest_id=99,
                        problem_index="A",
                        name="Missing problem",
                    ),
                    reason="Stretch 题。",
                    score=50,
                ),
            ),
        )

        with pytest.raises(DatabaseError, match="missing"):
            with connection:
                DailyPlanRepository(connection).replace(profile_id, plan, CREATED_AT)

        assert (
            connection.execute("SELECT COUNT(*) FROM daily_plans").fetchone()[0] == 0
        )
