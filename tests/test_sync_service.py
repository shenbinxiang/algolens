"""Integration tests from mocked Codeforces responses to SQLite storage."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest

from algolens.cf_client import CodeforcesClient
from algolens.database import connect_database, initialize_database
from algolens.sync_service import SubmissionSyncError, SubmissionSyncService

SYNC_TIME = datetime(
    2026, 7, 21, 12, 0, tzinfo=timezone(timedelta(hours=8))
)


def _problem(*, include_optional: bool = True) -> dict[str, Any]:
    problem: dict[str, Any] = {
        "contestId": 1,
        "index": "A",
        "name": "Theatre Square",
    }
    if include_optional:
        problem.update({"rating": 1000, "tags": ["math", "geometry"]})
    return problem


def _submission(
    submission_id: int,
    *,
    participant_type: str | None = "CONTESTANT",
    include_optional_problem: bool = True,
    source: str | None = None,
    author_handle: str | None = None,
) -> dict[str, Any]:
    submission: dict[str, Any] = {
        "id": submission_id,
        "creationTimeSeconds": 1_700_000_000,
        "problem": _problem(include_optional=include_optional_problem),
        "verdict": "OK",
        "programmingLanguage": "GNU C++17",
        "passedTestCount": 10,
        "timeConsumedMillis": 31,
        "memoryConsumedBytes": 1024,
    }
    if participant_type is not None:
        submission["author"] = {"participantType": participant_type}
    if author_handle is not None:
        submission.setdefault("author", {})["members"] = [{"handle": author_handle}]
    if source is not None:
        submission["source"] = source
    return submission


def _mock_client(
    submissions: list[dict[str, Any]],
    *,
    user: dict[str, Any] | None = None,
    authenticated: bool = False,
) -> CodeforcesClient:
    user = user or {"handle": "tourist", "rating": 3858, "maxRating": 4009}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user.info"):
            result: Any = [user]
        elif request.url.path.endswith("/user.status"):
            assert request.url.params["handle"] == user["handle"]
            result = submissions
        else:
            raise AssertionError(f"unexpected endpoint: {request.url.path}")
        return httpx.Response(200, json={"status": "OK", "result": result})

    return CodeforcesClient(
        transport=httpx.MockTransport(handler),
        clock=lambda: 0.0,
        sleeper=lambda seconds: None,
        api_key="fake-key" if authenticated else None,
        api_secret="fake-secret" if authenticated else None,
        unix_time=lambda: 1_784_588_660,
        signature_nonce=lambda: "123456",
    )


def _table_count(database_path: Path, table: str) -> int:
    with connect_database(database_path) as connection:
        return int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_first_sync_persists_profile_problem_and_submissions(tmp_path: Path) -> None:
    """A mocked API sync stores normalized facts and one shared problem row."""
    database_path = tmp_path / "algolens.db"
    submissions = [
        _submission(101, participant_type="CONTESTANT"),
        _submission(102, participant_type="PRACTICE"),
    ]

    with _mock_client(submissions) as client:
        result = SubmissionSyncService(
            database_path, client, now=lambda: SYNC_TIME
        ).sync_handle("tourist")

    assert result.fetched_submissions == 2
    assert result.inserted_submissions == 2
    assert result.synced_at.isoformat() == "2026-07-21T04:00:00+00:00"
    with connect_database(database_path) as connection:
        profile = connection.execute("SELECT * FROM profiles").fetchone()
        problem = connection.execute("SELECT * FROM problems").fetchone()
        stored = connection.execute(
            "SELECT * FROM submissions ORDER BY submission_id"
        ).fetchall()

    assert profile["cf_handle"] == "tourist"
    assert profile["current_rating"] == 3858
    assert profile["last_synced_at"] == "2026-07-21T04:00:00Z"
    assert json.loads(problem["tags_json"]) == ["math", "geometry"]
    assert [row["participant_type"] for row in stored] == ["CONTESTANT", "PRACTICE"]
    assert stored[0]["submitted_at"] == "2023-11-14T22:13:20Z"


def test_repeated_sync_does_not_duplicate_submissions(tmp_path: Path) -> None:
    """The public submission ID makes repeated synchronization idempotent."""
    database_path = tmp_path / "algolens.db"
    submissions = [_submission(101), _submission(102)]

    with _mock_client(submissions) as client:
        service = SubmissionSyncService(database_path, client, now=lambda: SYNC_TIME)
        first = service.sync_handle("tourist")
        second = service.sync_handle("tourist")

    assert first.inserted_submissions == 2
    assert second.inserted_submissions == 0
    assert _table_count(database_path, "profiles") == 1
    assert _table_count(database_path, "problems") == 1
    assert _table_count(database_path, "submissions") == 2


def test_authenticated_resync_adds_source_without_losing_idempotency(
    tmp_path: Path,
) -> None:
    """An existing public row gains source once and keeps it after anonymous sync."""
    database_path = tmp_path / "algolens.db"
    public_submission = _submission(101)
    sourced_submission = _submission(
        101,
        source="int main() { return 0; }",
        author_handle="tourist",
    )

    with _mock_client([public_submission]) as client:
        service = SubmissionSyncService(database_path, client, now=lambda: SYNC_TIME)
        first = service.sync_handle("tourist")
    with _mock_client([sourced_submission], authenticated=True) as client:
        service = SubmissionSyncService(database_path, client, now=lambda: SYNC_TIME)
        authenticated = service.sync_handle("tourist")
    with _mock_client([public_submission]) as client:
        service = SubmissionSyncService(database_path, client, now=lambda: SYNC_TIME)
        anonymous_again = service.sync_handle("tourist")

    assert first.inserted_submissions == 1
    assert authenticated.inserted_submissions == 0
    assert authenticated.source_submissions == 1
    assert anonymous_again.inserted_submissions == 0
    assert anonymous_again.source_submissions == 0
    with connect_database(database_path) as connection:
        rows = connection.execute("SELECT * FROM submissions").fetchall()
    assert len(rows) == 1
    assert rows[0]["source_code"] == "int main() { return 0; }"
    assert rows[0]["source_synced_at"] == "2026-07-21T04:00:00Z"


def test_missing_optional_fields_are_persisted_safely(tmp_path: Path) -> None:
    """Unrated users/problems and absent tags or submission metadata remain valid."""
    database_path = tmp_path / "algolens.db"
    submission = {
        "id": 201,
        "creationTimeSeconds": 1_700_000_000,
        "problem": _problem(include_optional=False),
    }

    with _mock_client([submission], user={"handle": "new_user"}) as client:
        result = SubmissionSyncService(
            database_path, client, now=lambda: SYNC_TIME
        ).sync_handle("new_user")

    assert result.inserted_submissions == 1
    with connect_database(database_path) as connection:
        profile = connection.execute("SELECT * FROM profiles").fetchone()
        problem = connection.execute("SELECT * FROM problems").fetchone()
        stored = connection.execute("SELECT * FROM submissions").fetchone()

    assert profile["current_rating"] is None
    assert profile["max_rating"] is None
    assert problem["rating"] is None
    assert json.loads(problem["tags_json"]) == []
    assert stored["verdict"] is None
    assert stored["participant_type"] is None


def test_missing_fields_do_not_erase_previously_known_values(tmp_path: Path) -> None:
    """A later sparse API object preserves richer profile and problem facts."""
    database_path = tmp_path / "algolens.db"
    with _mock_client([_submission(101)]) as client:
        SubmissionSyncService(
            database_path, client, now=lambda: SYNC_TIME
        ).sync_handle("tourist")

    sparse_submission = {
        "id": 102,
        "creationTimeSeconds": 1_700_000_001,
        "problem": _problem(include_optional=False),
    }
    with _mock_client([sparse_submission], user={"handle": "tourist"}) as client:
        SubmissionSyncService(
            database_path, client, now=lambda: SYNC_TIME
        ).sync_handle("tourist")

    with connect_database(database_path) as connection:
        profile = connection.execute("SELECT * FROM profiles").fetchone()
        problem = connection.execute("SELECT * FROM problems").fetchone()

    assert profile["current_rating"] == 3858
    assert profile["max_rating"] == 4009
    assert problem["rating"] == 1000
    assert json.loads(problem["tags_json"]) == ["math", "geometry"]


def test_empty_submission_history_still_updates_profile(tmp_path: Path) -> None:
    """A valid user with no submissions is a successful, empty synchronization."""
    database_path = tmp_path / "algolens.db"

    with _mock_client([]) as client:
        result = SubmissionSyncService(
            database_path, client, now=lambda: SYNC_TIME
        ).sync_handle("tourist")

    assert result.fetched_submissions == 0
    assert result.inserted_submissions == 0
    assert _table_count(database_path, "profiles") == 1
    assert _table_count(database_path, "problems") == 0
    assert _table_count(database_path, "submissions") == 0


def test_database_failure_rolls_back_whole_sync(tmp_path: Path) -> None:
    """A submission failure leaves no partially persisted profile or problem."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            CREATE TRIGGER reject_submission
            BEFORE INSERT ON submissions
            WHEN NEW.submission_id = 102
            BEGIN
                SELECT RAISE(ABORT, 'forced test failure');
            END
            """
        )

    with _mock_client([_submission(101), _submission(102)]) as client:
        service = SubmissionSyncService(database_path, client, now=lambda: SYNC_TIME)
        with pytest.raises(SubmissionSyncError, match="全部回滚"):
            service.sync_handle("tourist")

    assert _table_count(database_path, "profiles") == 0
    assert _table_count(database_path, "problems") == 0
    assert _table_count(database_path, "submissions") == 0


def test_naive_sync_clock_is_rejected_before_writes(tmp_path: Path) -> None:
    """UTC persistence never silently interprets a timezone-naive clock."""
    database_path = tmp_path / "algolens.db"

    with _mock_client([]) as client:
        service = SubmissionSyncService(
            database_path, client, now=lambda: datetime(2026, 7, 21, 12, 0)
        )
        with pytest.raises(ValueError, match="timezone-aware"):
            service.sync_handle("tourist")

    assert _table_count(database_path, "profiles") == 0
