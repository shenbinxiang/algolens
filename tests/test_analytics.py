"""Unit tests for deterministic training statistics."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from algolens.analytics import (
    analyze_training_focus,
    assess_tag_weaknesses,
    calculate_training_statistics,
)
from algolens.models import AnalyticsSubmission, DifficultyStatistics, TagStatistics


def _submission(
    submission_id: int,
    *,
    contest_id: int,
    index: str,
    verdict: str | None,
    rating: int | None,
    tags: tuple[str, ...],
    hour: int,
) -> AnalyticsSubmission:
    """Build a concise normalized submission fixture."""
    return AnalyticsSubmission(
        submission_id=submission_id,
        contest_id=contest_id,
        problem_index=index,
        problem_name=f"Problem {contest_id}{index}",
        verdict=verdict,
        rating=rating,
        tags=tags,
        submitted_at=datetime(2026, 7, 21, hour, tzinfo=timezone.utc),
    )


def test_statistics_count_submissions_and_unique_solved_problems() -> None:
    """Repeated accepted submissions count once in the solved-problem metric."""
    submissions = [
        _submission(
            1,
            contest_id=1,
            index="A",
            verdict="WRONG_ANSWER",
            rating=800,
            tags=("math", "geometry"),
            hour=1,
        ),
        _submission(
            2,
            contest_id=1,
            index="A",
            verdict="OK",
            rating=800,
            tags=("math", "geometry"),
            hour=2,
        ),
        _submission(
            3,
            contest_id=2,
            index="B",
            verdict="WRONG_ANSWER",
            rating=1100,
            tags=("math", "strings"),
            hour=3,
        ),
        _submission(
            4,
            contest_id=3,
            index="A",
            verdict="OK",
            rating=None,
            tags=("implementation",),
            hour=4,
        ),
        _submission(
            5,
            contest_id=1,
            index="A",
            verdict="OK",
            rating=800,
            tags=("math", "geometry"),
            hour=5,
        ),
        _submission(
            6,
            contest_id=4,
            index="C",
            verdict=None,
            rating=1100,
            tags=("strings",),
            hour=6,
        ),
    ]

    result = calculate_training_statistics(submissions, recent_limit=3)

    assert result.submission_count == 6
    assert result.accepted_submission_count == 3
    assert result.wrong_answer_count == 2
    assert result.solved_problem_count == 2
    assert [item.submission_id for item in result.recent_submissions] == [6, 5, 4]
    assert [item.model_dump() for item in result.difficulty_statistics] == [
        {
            "rating": 800,
            "attempted_problem_count": 1,
            "solved_problem_count": 1,
        },
        {
            "rating": 1100,
            "attempted_problem_count": 2,
            "solved_problem_count": 0,
        },
        {
            "rating": None,
            "attempted_problem_count": 1,
            "solved_problem_count": 1,
        },
    ]
    assert [item.model_dump() for item in result.tag_statistics] == [
        {
            "tag": "math",
            "attempted_problem_count": 2,
            "solved_problem_count": 1,
        },
        {
            "tag": "strings",
            "attempted_problem_count": 2,
            "solved_problem_count": 0,
        },
        {
            "tag": "geometry",
            "attempted_problem_count": 1,
            "solved_problem_count": 1,
        },
        {
            "tag": "implementation",
            "attempted_problem_count": 1,
            "solved_problem_count": 1,
        },
    ]


def test_statistics_keep_unrated_and_untagged_problems() -> None:
    """Missing optional Codeforces rating and tags do not break statistics."""
    result = calculate_training_statistics(
        [
            _submission(
                1,
                contest_id=1,
                index="A",
                verdict=None,
                rating=None,
                tags=(),
                hour=1,
            )
        ]
    )

    assert result.solved_problem_count == 0
    assert result.difficulty_statistics == (
        DifficultyStatistics(
            rating=None, attempted_problem_count=1, solved_problem_count=0
        ),
    )
    assert result.tag_statistics == ()


def test_recent_submissions_use_submission_id_to_break_time_ties() -> None:
    """Recent ordering is stable when Codeforces timestamps are identical."""
    first = _submission(
        1,
        contest_id=1,
        index="A",
        verdict="OK",
        rating=800,
        tags=("math",),
        hour=1,
    )
    second = first.model_copy(update={"submission_id": 2})

    result = calculate_training_statistics([first, second], recent_limit=1)

    assert [item.submission_id for item in result.recent_submissions] == [2]


def test_recent_limit_must_be_positive() -> None:
    """The public function rejects an invalid recent-submission limit."""
    with pytest.raises(ValueError, match="recent_limit"):
        calculate_training_statistics([], recent_limit=0)


def test_training_focus_finds_pending_and_repeated_wrong_answer_problems() -> None:
    """Never-AC and repeated-WA findings are separate and explain their evidence."""
    submissions = [
        _submission(
            1,
            contest_id=1,
            index="A",
            verdict="WRONG_ANSWER",
            rating=800,
            tags=("math",),
            hour=1,
        ),
        _submission(
            2,
            contest_id=1,
            index="A",
            verdict="WRONG_ANSWER",
            rating=800,
            tags=("math",),
            hour=2,
        ),
        _submission(
            3,
            contest_id=2,
            index="B",
            verdict="WRONG_ANSWER",
            rating=900,
            tags=("dp",),
            hour=3,
        ),
        _submission(
            4,
            contest_id=2,
            index="B",
            verdict="WRONG_ANSWER",
            rating=900,
            tags=("dp",),
            hour=4,
        ),
        _submission(
            5,
            contest_id=2,
            index="B",
            verdict="OK",
            rating=900,
            tags=("dp",),
            hour=5,
        ),
        _submission(
            6,
            contest_id=3,
            index="C",
            verdict="TIME_LIMIT_EXCEEDED",
            rating=1000,
            tags=("graphs",),
            hour=6,
        ),
    ]

    analysis = analyze_training_focus(submissions)

    assert [
        (item.contest_id, item.problem_index) for item in analysis.pending_problems
    ] == [(1, "A"), (3, "C")]
    assert [
        (item.contest_id, item.problem_index)
        for item in analysis.repeated_wrong_answer_problems
    ] == [(2, "B"), (1, "A")]
    assert analysis.repeated_wrong_answer_problems[0].is_solved is True
    assert "已尝试 2 次" in analysis.pending_problems[0].reason
    assert "尚未 AC" in analysis.pending_problems[0].reason


def test_tag_weakness_requires_enough_distinct_problems() -> None:
    """Low-accuracy tags with few attempts remain an evidence-gap, not a weakness."""
    assessments = assess_tag_weaknesses(
        [
            TagStatistics(
                tag="math", attempted_problem_count=3, solved_problem_count=1
            ),
            TagStatistics(
                tag="strings", attempted_problem_count=2, solved_problem_count=0
            ),
            TagStatistics(
                tag="graphs", attempted_problem_count=3, solved_problem_count=2
            ),
        ]
    )

    statuses = {item.tag: item for item in assessments}
    assert statuses["math"].status == "weak"
    assert statuses["math"].solve_rate == pytest.approx(1 / 3)
    assert "仅 AC 1 道" in statuses["math"].reason
    assert statuses["strings"].status == "insufficient_sample"
    assert "样本不足" in statuses["strings"].reason
    assert statuses["graphs"].status == "not_weak"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"minimum_attempted_problems": 0}, "minimum_attempted_problems"),
        ({"maximum_solve_rate": 1.1}, "maximum_solve_rate"),
    ],
)
def test_tag_weakness_rejects_invalid_thresholds(
    kwargs: dict[str, int | float], message: str
) -> None:
    """Caller-supplied weak-tag rules must stay within meaningful ranges."""
    with pytest.raises(ValueError, match=message):
        assess_tag_weaknesses([], **kwargs)


def test_training_focus_rejects_an_invalid_wrong_answer_threshold() -> None:
    """A repeated-WA rule cannot be weakened into a one-off failure rule."""
    with pytest.raises(ValueError, match="minimum_wrong_answers"):
        analyze_training_focus([], minimum_wrong_answers=1)
