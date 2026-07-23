"""Tests for deterministic, traceable error profiles and checklists."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from algolens.analytics import build_error_profile
from algolens.database import (
    ReviewErrorRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.memory_service import MemoryService
from algolens.models import ReviewError, ReviewErrorDraft, ReviewSessionDraft

NOW = datetime(2026, 7, 22, 12, tzinfo=timezone.utc)


def _error(
    error_id: int,
    error_type: str,
    age_days: int,
    *,
    status: str = "confirmed",
) -> ReviewError:
    """Build one synthetic diagnosis without any real user code."""
    confirmed_at = (
        NOW - timedelta(days=age_days)
        if status in {"confirmed", "edited"}
        else None
    )
    return ReviewError(
        id=error_id,
        session_id=100 + error_id,
        error_type=error_type,
        summary=f"synthetic-{error_type}-{error_id}",
        confidence=0.8,
        user_status=status,
        created_at=NOW - timedelta(days=age_days),
        confirmed_at=confirmed_at,
    )


def test_error_profile_calculates_traceable_frequency_trend_and_ratio() -> None:
    """Every aggregate keeps source IDs and uses two explicit 30-day windows."""
    errors = (
        _error(1, "算法选择错误", 5),
        _error(2, "算法选择错误", 10),
        _error(3, "算法选择错误", 40),
        _error(4, "边界条件", 2),
        _error(5, "边界条件", 35),
        _error(6, "边界条件", 40),
        _error(7, "边界条件", 45),
        _error(8, "初始化错误", 3),
        _error(9, "初始化错误", 33),
        _error(10, "读题错误", 90),
        _error(11, "信息不足", 1, status="edited"),
        _error(12, "边界条件", 1, status="candidate"),
        _error(13, "算法选择错误", 1, status="rejected"),
    )

    profile = build_error_profile(errors, now=NOW)

    assert profile.total_confirmed_errors == 11
    assert profile.source_error_ids == tuple(range(1, 12))
    assert [item.error_type for item in profile.frequencies[:3]] == [
        "边界条件",
        "算法选择错误",
        "初始化错误",
    ]
    assert profile.frequencies[0].count == 4
    assert profile.frequencies[0].source_error_ids == (4, 5, 6, 7)

    trends = {item.error_type: item for item in profile.trends}
    assert trends["算法选择错误"].recent_count == 2
    assert trends["算法选择错误"].previous_count == 1
    assert trends["算法选择错误"].direction == "increasing"
    assert trends["边界条件"].change == -2
    assert trends["边界条件"].direction == "decreasing"
    assert trends["初始化错误"].direction == "stable"
    assert "读题错误" not in trends

    breakdown = profile.category_breakdown
    assert breakdown.algorithm_knowledge_count == 3
    assert breakdown.implementation_count == 6
    assert breakdown.other_count == 2
    assert breakdown.algorithm_knowledge_ratio == pytest.approx(1 / 3)
    assert breakdown.implementation_ratio == pytest.approx(2 / 3)
    assert breakdown.algorithm_source_error_ids == (1, 2, 3)
    assert breakdown.implementation_source_error_ids == (4, 5, 6, 7, 8, 9)
    assert breakdown.other_source_error_ids == (10, 11)

    assert [item.error_type for item in profile.checklist[:3]] == [
        "边界条件",
        "算法选择错误",
        "初始化错误",
    ]
    assert profile.checklist[0].source_error_ids == (4, 5, 6, 7)
    assert "最小输入" in profile.checklist[0].text


def test_empty_error_profile_avoids_false_conclusions() -> None:
    """No confirmed evidence produces empty findings and zero safe ratios."""
    profile = build_error_profile(
        (
            _error(1, "边界条件", 1, status="candidate"),
            _error(2, "下标错误", 1, status="rejected"),
        ),
        now=NOW,
    )

    assert profile.total_confirmed_errors == 0
    assert profile.source_error_ids == ()
    assert profile.frequencies == ()
    assert profile.trends == ()
    assert profile.checklist == ()
    assert profile.category_breakdown.algorithm_knowledge_ratio == 0.0
    assert profile.category_breakdown.implementation_ratio == 0.0


def test_error_profile_rejects_invalid_clock_or_checklist_limit() -> None:
    """Public inputs fail clearly before any misleading profile is produced."""
    with pytest.raises(ValueError, match="timezone-aware"):
        build_error_profile((), now=datetime(2026, 7, 22, 12))
    with pytest.raises(ValueError, match="checklist_limit"):
        build_error_profile((), now=NOW, checklist_limit=0)


def test_memory_service_profile_excludes_inactive_errors(tmp_path: Path) -> None:
    """The SQLite integration exposes only user-confirmed traceable conclusions."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        with connection:
            profile_id = int(
                connection.execute(
                    """
                    INSERT INTO profiles (cf_handle, created_at, updated_at)
                    VALUES ('profile_user', ?, ?)
                    """,
                    ("2026-07-22T12:00:00Z", "2026-07-22T12:00:00Z"),
                ).lastrowid
            )
            session = ReviewSessionRepository(connection).create(
                profile_id,
                ReviewSessionDraft(
                    problem_ref="synthetic problem",
                    statement_text="synthetic statement",
                    constraints_text="1 <= n <= 10",
                    source_code="synthetic line",
                    initial_approach="synthetic approach",
                ),
                NOW,
            )
            repository = ReviewErrorRepository(connection)
            ids: dict[str, int] = {}
            for status, error_type in (
                ("candidate", "边界条件"),
                ("rejected", "下标错误"),
                ("confirmed", "算法选择错误"),
                ("edited", "初始化错误"),
            ):
                error = repository.create_candidate(
                    session.id,
                    ReviewErrorDraft(
                        error_type=error_type,
                        summary=f"synthetic-{status}",
                        confidence=0.8,
                    ),
                    NOW,
                )
                if status != "candidate":
                    error = repository.update_user_status(error.id, status, NOW)
                ids[status] = error.id

    profile = MemoryService(
        database_path,
        now=lambda: NOW,
    ).build_error_profile(profile_id)

    assert profile.source_error_ids == (ids["confirmed"], ids["edited"])
    assert ids["candidate"] not in profile.source_error_ids
    assert ids["rejected"] not in profile.source_error_ids
    assert {
        source_id
        for item in profile.frequencies
        for source_id in item.source_error_ids
    } == {ids["confirmed"], ids["edited"]}
