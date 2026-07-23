"""Local cache service for the Codeforces global problemset."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from algolens.database import (
    DatabaseError,
    ProblemsetCacheRepository,
    connect_database,
    initialize_database,
)
from algolens.models import CodeforcesProblemset, ProblemsetCacheResult

DEFAULT_PROBLEMSET_CACHE_TTL = timedelta(hours=24)


class ProblemsetClient(Protocol):
    """Codeforces method needed by the global-problemset cache."""

    def get_problemset(self) -> CodeforcesProblemset:
        """Return one validated global Codeforces problemset."""
        ...


class ProblemsetCacheError(RuntimeError):
    """Raised when the local problemset cache cannot be safely used."""


class ProblemsetCacheService:
    """Read a fresh local problemset snapshot or refresh it from Codeforces."""

    def __init__(
        self,
        database_path: str | Path,
        client: ProblemsetClient,
        *,
        cache_ttl: timedelta = DEFAULT_PROBLEMSET_CACHE_TTL,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if cache_ttl <= timedelta(0):
            raise ValueError("cache_ttl must be positive")
        self._database_path = Path(database_path)
        self._client = client
        self._cache_ttl = cache_ttl
        self._now = now or (lambda: datetime.now(timezone.utc))

    def get_problemset(self, *, force_refresh: bool = False) -> ProblemsetCacheResult:
        """Return cached data when fresh, or fetch and persist a fresh snapshot."""
        now = self._get_utc_now()
        self._prepare_database()
        cached = self._load_fresh_cache(now, force_refresh=force_refresh)
        if cached is not None:
            return cached

        problemset = self._client.get_problemset()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ProblemsetCacheError(
                "无法打开本地题库缓存，请检查 DATABASE_PATH 和写入权限。"
            ) from exc

        try:
            with connection:
                ProblemsetCacheRepository(connection).replace(problemset, now)
        except (DatabaseError, sqlite3.Error) as exc:
            raise ProblemsetCacheError(
                "保存 Codeforces 题库缓存失败，本次更改已全部回滚，请重试。"
            ) from exc
        finally:
            connection.close()

        return ProblemsetCacheResult(
            problemset=problemset,
            refreshed_at=now,
            from_cache=False,
        )

    def _load_fresh_cache(
        self, now: datetime, *, force_refresh: bool
    ) -> ProblemsetCacheResult | None:
        if force_refresh:
            return None
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ProblemsetCacheError(
                "无法读取本地题库缓存，请检查 DATABASE_PATH 和读取权限。"
            ) from exc

        try:
            cache = ProblemsetCacheRepository(connection)
            refreshed_at = cache.get_refreshed_at()
            if refreshed_at is None or now - refreshed_at >= self._cache_ttl:
                return None
            problemset = cache.load()
            if problemset is None:
                return None
            return ProblemsetCacheResult(
                problemset=problemset,
                refreshed_at=refreshed_at,
                from_cache=True,
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise ProblemsetCacheError(
                "本地题库缓存数据无效，请手动刷新题库后重试。"
            ) from exc
        finally:
            connection.close()

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise ProblemsetCacheError(
                "无法初始化本地题库缓存，请检查 DATABASE_PATH 和写入权限。"
            ) from exc

    def _get_utc_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("cache clock must return a timezone-aware datetime")
        return now.astimezone(timezone.utc)
