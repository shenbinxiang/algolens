"""Service orchestration for the deterministic dashboard and daily plan."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path

from algolens.analytics import analyze_training_focus, calculate_training_statistics
from algolens.database import (
    DailyPlanRepository,
    DashboardRepository,
    DatabaseError,
    connect_database,
    initialize_database,
)
from algolens.models import (
    CodeforcesProblemset,
    DashboardSnapshot,
    DailyTrainingPlan,
)
from algolens.recommender import build_daily_training_plan


class DashboardServiceError(RuntimeError):
    """Raised when dashboard facts or daily-plan changes cannot be persisted."""


class DashboardService:
    """Load dashboard facts and safely persist deterministic daily-plan changes."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        profile_id: int | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._database_path = Path(database_path)
        self._profile_id = profile_id
        self._now = now or (lambda: datetime.now(timezone.utc))

    def load_snapshot(self, plan_date: date) -> DashboardSnapshot | None:
        """Load one profile's statistics, training findings, and plan for a local date."""
        self._prepare_database()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise DashboardServiceError("无法打开本地数据看板，请检查数据库路径和权限。") from exc

        try:
            repository = DashboardRepository(connection)
            profile = self._load_profile(repository)
            if profile is None:
                return None
            submissions = repository.list_analytics_submissions(profile.id)
            return DashboardSnapshot(
                profile=profile,
                statistics=calculate_training_statistics(submissions),
                training_focus=analyze_training_focus(submissions),
                daily_plan_items=repository.list_daily_plan_items(profile.id, plan_date),
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise DashboardServiceError("读取训练数据失败，请重新同步后重试。") from exc
        finally:
            connection.close()

    def generate_daily_plan(
        self, plan_date: date, problemset: CodeforcesProblemset
    ) -> DailyTrainingPlan:
        """Build and save a deterministic plan from the supplied cached problemset."""
        self._prepare_database()
        now = self._get_utc_now()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise DashboardServiceError("无法保存今日训练计划，请检查数据库路径和权限。") from exc

        try:
            with connection:
                dashboard = DashboardRepository(connection)
                profile = self._load_profile(dashboard)
                if profile is None:
                    raise DashboardServiceError("请先同步 Codeforces Handle，再生成今日训练。")
                submissions = dashboard.list_analytics_submissions(profile.id)
                plan = build_daily_training_plan(
                    problemset,
                    submissions,
                    analyze_training_focus(submissions),
                    current_rating=profile.current_rating,
                    plan_date=plan_date,
                )
                DailyPlanRepository(connection).replace(profile.id, plan, now)
                return plan
        except DashboardServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise DashboardServiceError("保存今日训练计划失败，本次更改已全部回滚。") from exc
        finally:
            connection.close()

    def update_daily_plan_status(self, item_id: int, status: str) -> None:
        """Mark a saved item completed or skipped and keep a UTC completion time."""
        if status not in {"completed", "skipped"}:
            raise ValueError("status must be completed or skipped")
        self._prepare_database()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise DashboardServiceError("无法更新训练状态，请检查数据库路径和权限。") from exc

        try:
            with connection:
                DashboardRepository(connection).update_daily_plan_status(
                    item_id,
                    status,
                    self._get_utc_now(),
                    profile_id=self._profile_id,
                )
        except (DatabaseError, sqlite3.Error) as exc:
            raise DashboardServiceError("更新训练状态失败，请重试。") from exc
        finally:
            connection.close()

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise DashboardServiceError("无法初始化本地数据看板，请检查数据库路径和权限。") from exc

    def _get_utc_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("dashboard clock must return a timezone-aware datetime")
        return now.astimezone(timezone.utc)

    def _load_profile(
        self, repository: DashboardRepository
    ):
        if self._profile_id is None:
            return repository.get_latest_profile()
        return repository.get_profile(self._profile_id)
