"""Transactional orchestration for Codeforces profile and submission sync."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from algolens.database import (
    DatabaseError,
    ProblemRepository,
    ProfileRepository,
    SubmissionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    CodeforcesSubmission,
    CodeforcesUser,
    SubmissionSyncResult,
)


class CodeforcesSyncClient(Protocol):
    """Codeforces methods required by the synchronization workflow."""

    def get_user_info(self, handle: str) -> CodeforcesUser:
        """Return one validated Codeforces user."""
        ...

    def get_user_submissions(
        self, handle: str, *, from_index: int = 1, count: int = 1000
    ) -> list[CodeforcesSubmission]:
        """Return validated submissions for one user."""
        ...


class SubmissionSyncError(RuntimeError):
    """Raised when validated Codeforces data cannot be persisted atomically."""


class SubmissionSyncService:
    """Fetch and atomically persist a Codeforces user's public submissions."""

    def __init__(
        self,
        database_path: str | Path,
        client: CodeforcesSyncClient,
        *,
        user_id: int | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._database_path = Path(database_path)
        self._client = client
        self._user_id = user_id
        self._now = now or (lambda: datetime.now(timezone.utc))

    def sync_handle(self, handle: str, *, count: int = 1000) -> SubmissionSyncResult:
        """Fetch one handle and persist all returned rows in a single transaction."""
        self._prepare_database()
        user = self._client.get_user_info(handle)
        submissions = self._client.get_user_submissions(user.handle, count=count)
        synced_at = self._now()
        if synced_at.tzinfo is None or synced_at.utcoffset() is None:
            raise ValueError("sync clock must return a timezone-aware datetime")

        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise SubmissionSyncError(
                "无法打开本地数据库，请检查 DATABASE_PATH 和写入权限。"
            ) from exc

        try:
            with connection:
                profiles = ProfileRepository(connection)
                problems = ProblemRepository(connection)
                stored_submissions = SubmissionRepository(connection)
                profile_id = (
                    profiles.upsert(user, synced_at)
                    if self._user_id is None
                    else profiles.update_owned(self._user_id, user, synced_at)
                )
                inserted_count = 0
                for submission in submissions:
                    problem_id = problems.upsert(submission.problem, synced_at)
                    inserted_count += stored_submissions.insert(
                        profile_id, problem_id, submission, synced_at
                    )
        except (DatabaseError, sqlite3.Error) as exc:
            raise SubmissionSyncError(
                "保存 Codeforces 同步数据失败，本次更改已全部回滚，请重试。"
            ) from exc
        finally:
            connection.close()

        return SubmissionSyncResult(
            profile_id=profile_id,
            handle=user.handle,
            fetched_submissions=len(submissions),
            inserted_submissions=inserted_count,
            source_submissions=sum(
                submission.source_code is not None for submission in submissions
            ),
            synced_at=synced_at.astimezone(timezone.utc),
        )

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise SubmissionSyncError(
                "无法初始化本地数据库，请检查 DATABASE_PATH 和写入权限。"
            ) from exc
