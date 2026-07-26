"""Tests for the safe, synthetic demo database command."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from algolens.dashboard_service import DashboardService
from algolens.memory_service import MemoryService
from scripts.create_demo_data import DemoDataError, create_demo_database

NOW = datetime(2026, 7, 24, 10, tzinfo=timezone.utc)
PLAN_DATE = date(2026, 7, 24)


def test_demo_database_exercises_the_main_read_only_pages(tmp_path: Path) -> None:
    """The demo shows statistics, confirmed memory, and today's three tasks."""
    database_path = tmp_path / "algolens-demo.db"

    created_path = create_demo_database(
        database_path,
        now=NOW,
        plan_date=PLAN_DATE,
    )

    assert created_path == database_path
    snapshot = DashboardService(
        database_path,
        now=lambda: NOW,
    ).load_snapshot(PLAN_DATE)
    assert snapshot is not None
    assert snapshot.profile.cf_handle == "algolens_demo"
    assert snapshot.statistics.submission_count == 5
    assert snapshot.statistics.solved_problem_count == 2
    assert [item.tag for item in snapshot.training_focus.weak_tags] == ["math"]
    assert [item.task_type for item in snapshot.daily_plan_items] == [
        "upsolve",
        "weak_tag",
        "stretch",
    ]

    error_profile = MemoryService(
        database_path,
        now=lambda: NOW,
    ).build_error_profile(snapshot.profile.id)
    assert error_profile.total_confirmed_errors == 2
    assert {item.error_type for item in error_profile.frequencies} == {
        "整型溢出",
        "边界条件",
    }


def test_demo_database_never_overwrites_an_existing_file(tmp_path: Path) -> None:
    """A repeated command stops before changing the first demo database."""
    database_path = tmp_path / "algolens-demo.db"
    create_demo_database(database_path, now=NOW, plan_date=PLAN_DATE)
    original_bytes = database_path.read_bytes()

    with pytest.raises(DemoDataError, match="不会覆盖"):
        create_demo_database(database_path, now=NOW, plan_date=PLAN_DATE)

    assert database_path.read_bytes() == original_bytes
