"""Tests for local caching of the Codeforces global problemset."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from algolens.database import connect_database
from algolens.models import (
    CodeforcesProblem,
    CodeforcesProblemset,
)
from algolens.problemset_cache import ProblemsetCacheError, ProblemsetCacheService


class MutableClock:
    """A deterministic timezone-aware clock that tests can advance."""

    def __init__(self) -> None:
        self.now = datetime(2026, 7, 21, 12, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        """Return the current test time."""
        return self.now


class FakeProblemsetClient:
    """Return prepared validated problemsets while recording network calls."""

    def __init__(self, problemsets: list[CodeforcesProblemset]) -> None:
        self._problemsets = problemsets
        self.call_count = 0

    def get_problemset(self) -> CodeforcesProblemset:
        """Return the next mocked response without making an HTTP request."""
        result = self._problemsets[min(self.call_count, len(self._problemsets) - 1)]
        self.call_count += 1
        return result


def _problemset(*, name: str = "Theatre Square") -> CodeforcesProblemset:
    """Build one validated one-problem Codeforces response."""
    return CodeforcesProblemset(
        problems=[
            CodeforcesProblem(
                contestId=1,
                index="A",
                name=name,
                rating=1000,
                tags=["math"],
            )
        ],
        problemStatistics=[{"contestId": 1, "index": "A", "solvedCount": 100_000}],
    )


def test_fresh_problemset_cache_avoids_a_second_client_call(tmp_path: Path) -> None:
    """The same fresh snapshot is read from SQLite instead of Codeforces."""
    client = FakeProblemsetClient([_problemset()])
    service = ProblemsetCacheService(tmp_path / "algolens.db", client, now=MutableClock())

    first = service.get_problemset()
    second = service.get_problemset()

    assert first.from_cache is False
    assert second.from_cache is True
    assert client.call_count == 1
    assert second.problemset.problems[0].name == "Theatre Square"
    assert second.problemset.problem_statistics[0].solved_count == 100_000


def test_expired_problemset_cache_refreshes_from_client(tmp_path: Path) -> None:
    """An expired snapshot fetches a new response and replaces cached details."""
    clock = MutableClock()
    client = FakeProblemsetClient([_problemset(name="Old name"), _problemset(name="New name")])
    service = ProblemsetCacheService(
        tmp_path / "algolens.db",
        client,
        cache_ttl=timedelta(hours=24),
        now=clock,
    )

    service.get_problemset()
    clock.now += timedelta(hours=24)
    refreshed = service.get_problemset()

    assert refreshed.from_cache is False
    assert refreshed.problemset.problems[0].name == "New name"
    assert client.call_count == 2


def test_force_refresh_bypasses_a_fresh_local_snapshot(tmp_path: Path) -> None:
    """A manual refresh always makes one new Codeforces request."""
    client = FakeProblemsetClient([_problemset(name="First"), _problemset(name="Second")])
    service = ProblemsetCacheService(tmp_path / "algolens.db", client, now=MutableClock())

    service.get_problemset()
    refreshed = service.get_problemset(force_refresh=True)

    assert refreshed.from_cache is False
    assert refreshed.problemset.problems[0].name == "Second"
    assert client.call_count == 2


def test_incomplete_problemset_rolls_back_cache_replacement(tmp_path: Path) -> None:
    """A problem without statistics cannot leave a partial local snapshot behind."""
    incomplete_problemset = CodeforcesProblemset(
        problems=[
            CodeforcesProblem(
                contestId=1,
                index="A",
                name="Theatre Square",
                rating=1000,
                tags=["math"],
            ),
            CodeforcesProblem(
                contestId=1,
                index="B",
                name="Spreadsheets",
                rating=1200,
                tags=["implementation"],
            ),
        ],
        problemStatistics=[{"contestId": 1, "index": "A", "solvedCount": 100_000}],
    )
    database_path = tmp_path / "algolens.db"
    service = ProblemsetCacheService(
        database_path,
        FakeProblemsetClient([incomplete_problemset]),
        now=MutableClock(),
    )

    with pytest.raises(ProblemsetCacheError, match="全部回滚"):
        service.get_problemset()

    with connect_database(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM problems").fetchone()[0] == 0
        assert (
            connection.execute("SELECT COUNT(*) FROM problemset_cache").fetchone()[0]
            == 0
        )


@pytest.mark.parametrize("cache_ttl", [timedelta(0), timedelta(seconds=-1)])
def test_cache_ttl_must_be_positive(cache_ttl: timedelta, tmp_path: Path) -> None:
    """A non-positive cache lifetime is rejected before any database use."""
    with pytest.raises(ValueError, match="cache_ttl"):
        ProblemsetCacheService(
            tmp_path / "algolens.db",
            FakeProblemsetClient([_problemset()]),
            cache_ttl=cache_ttl,
        )
