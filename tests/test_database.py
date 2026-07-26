"""Tests for SQLite schema creation and versioned migrations."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from algolens.database import (
    SCHEMA_VERSION,
    DatabaseError,
    UnsupportedSchemaVersionError,
    connect_database,
    get_schema_version,
    initialize_database,
)

EXPECTED_COLUMNS = {
    "profiles": {
        "id",
        "cf_handle",
        "current_rating",
        "max_rating",
        "goal_rating",
        "hint_preference",
        "last_synced_at",
        "created_at",
        "updated_at",
        "user_id",
    },
    "problems": {
        "id",
        "contest_id",
        "problem_index",
        "name",
        "rating",
        "tags_json",
        "solved_count",
        "updated_at",
    },
    "submissions": {
        "submission_id",
        "profile_id",
        "problem_id",
        "verdict",
        "language",
        "passed_test_count",
        "time_ms",
        "memory_bytes",
        "participant_type",
        "source_code",
        "source_synced_at",
        "submitted_at",
        "synced_at",
    },
    "review_sessions": {
        "id",
        "profile_id",
        "problem_id",
        "problem_ref",
        "statement_text",
        "constraints_text",
        "source_code",
        "initial_approach",
        "verdict",
        "learning_pace",
        "thinking_mode",
        "current_stage",
        "hint_level",
        "stuck_count",
        "status",
        "created_at",
        "updated_at",
    },
    "review_messages": {
        "id",
        "session_id",
        "role",
        "content",
        "structured_json",
        "created_at",
    },
    "review_errors": {
        "id",
        "session_id",
        "error_type",
        "summary",
        "evidence_json",
        "confidence",
        "user_status",
        "user_note",
        "created_at",
        "confirmed_at",
    },
    "user_preferences": {"profile_id", "key", "value_json", "updated_at"},
    "daily_plans": {
        "id",
        "profile_id",
        "plan_date",
        "problem_id",
        "task_type",
        "reason",
        "status",
        "reflection",
        "created_at",
        "completed_at",
    },
    "agent_runs": {
        "id",
        "session_id",
        "model",
        "prompt_version",
        "input_summary_json",
        "raw_output",
        "parsed_output_json",
        "validation_status",
        "validation_errors_json",
        "latency_ms",
        "input_tokens",
        "output_tokens",
        "created_at",
    },
    "problemset_cache": {"cache_id", "refreshed_at"},
    "problemset_cache_entries": {"problem_id"},
    "users": {
        "id",
        "username",
        "username_normalized",
        "password_hash",
        "status",
        "failed_login_count",
        "locked_until",
        "cf_verified_at",
        "last_login_at",
        "password_changed_at",
        "created_at",
        "updated_at",
    },
    "user_credentials": {
        "user_id",
        "cf_api_key_ciphertext",
        "cf_api_key_nonce",
        "cf_api_secret_ciphertext",
        "cf_api_secret_nonce",
        "deepseek_api_key_ciphertext",
        "deepseek_api_key_nonce",
        "key_version",
        "cf_key_fingerprint",
        "cf_key_suffix",
        "cf_verified_at",
        "deepseek_verified_at",
        "updated_at",
    },
    "auth_sessions": {
        "id",
        "user_id",
        "token_hash",
        "csrf_token_hash",
        "created_at",
        "last_seen_at",
        "expires_at",
        "idle_expires_at",
        "revoked_at",
    },
    "auth_attempts": {
        "id",
        "username_normalized",
        "source_fingerprint",
        "action",
        "outcome",
        "created_at",
    },
}


def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}


def _insert_profile(connection: sqlite3.Connection, handle: str = "tourist") -> int:
    cursor = connection.execute(
        """
        INSERT INTO profiles (cf_handle, created_at, updated_at)
        VALUES (?, ?, ?)
        """,
        (handle, "2026-07-21T00:00:00Z", "2026-07-21T00:00:00Z"),
    )
    return int(cursor.lastrowid)


def _insert_problem(connection: sqlite3.Connection) -> int:
    cursor = connection.execute(
        """
        INSERT INTO problems (
            contest_id, problem_index, name, tags_json, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (1, "A", "Theatre Square", '["math"]', "2026-07-21T00:00:00Z"),
    )
    return int(cursor.lastrowid)


def test_first_initialization_creates_versioned_schema(tmp_path: Path) -> None:
    """The first initialization creates every documented table and version."""
    database_path = tmp_path / "nested" / "algolens.db"

    result = initialize_database(database_path)

    assert database_path.is_file()
    assert result.schema_version == SCHEMA_VERSION
    assert result.applied_versions == (1, 2, 3, 4, 5, 6)
    with connect_database(database_path) as connection:
        assert get_schema_version(connection) == SCHEMA_VERSION
        for table, expected_columns in EXPECTED_COLUMNS.items():
            assert _column_names(connection, table) == expected_columns


def test_repeated_initialization_is_idempotent(tmp_path: Path) -> None:
    """Initializing an up-to-date database performs no migration twice."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)

    result = initialize_database(database_path)

    assert result.schema_version == SCHEMA_VERSION
    assert result.applied_versions == ()


def test_version_one_database_upgrades_cache_and_review_preferences(
    tmp_path: Path,
) -> None:
    """An existing v1 database receives every later migration in order."""
    database_path = tmp_path / "algolens-v1.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute("CREATE TABLE problems (id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE submissions (submission_id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE review_sessions (id INTEGER PRIMARY KEY)")
        connection.execute("CREATE TABLE profiles (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO review_sessions (id) VALUES (1)")
        connection.execute("PRAGMA user_version = 1")

    result = initialize_database(database_path)

    assert result.schema_version == 6
    assert result.applied_versions == (2, 3, 4, 5, 6)
    with connect_database(database_path) as connection:
        assert _column_names(connection, "problemset_cache") == {
            "cache_id",
            "refreshed_at",
        }
        assert _column_names(connection, "problemset_cache_entries") == {"problem_id"}
        assert "thinking_mode" in _column_names(connection, "review_sessions")
        assert "learning_pace" in _column_names(connection, "review_sessions")
        assert "source_code" in _column_names(connection, "submissions")
        assert "source_synced_at" in _column_names(connection, "submissions")
        restored_preferences = connection.execute(
            "SELECT thinking_mode, learning_pace FROM review_sessions WHERE id = 1"
        ).fetchone()
        assert tuple(restored_preferences) == ("fast", "guided")


def test_connections_enforce_foreign_keys(tmp_path: Path) -> None:
    """Every managed connection rejects rows with missing parent records."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)

    with connect_database(database_path) as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO submissions (
                    submission_id, profile_id, problem_id, submitted_at, synced_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (100, 999, 999, "2026-07-21T00:00:00Z", "2026-07-21T00:00:00Z"),
            )


def test_profile_and_problem_unique_constraints(tmp_path: Path) -> None:
    """Documented profile and problem identities cannot be duplicated."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)

    with connect_database(database_path) as connection:
        _insert_profile(connection)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_profile(connection)

        _insert_problem(connection)
        with pytest.raises(sqlite3.IntegrityError):
            _insert_problem(connection)


def test_submission_id_is_unique(tmp_path: Path) -> None:
    """The Codeforces submission ID remains the idempotency key."""
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)

    with connect_database(database_path) as connection:
        profile_id = _insert_profile(connection)
        problem_id = _insert_problem(connection)
        values = (
            100,
            profile_id,
            problem_id,
            "2026-07-21T00:00:00Z",
            "2026-07-21T00:00:00Z",
        )
        connection.execute(
            """
            INSERT INTO submissions (
                submission_id, profile_id, problem_id, submitted_at, synced_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            values,
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO submissions (
                    submission_id, profile_id, problem_id, submitted_at, synced_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                values,
            )


def test_newer_schema_version_is_rejected(tmp_path: Path) -> None:
    """Older application code never mutates a database from a newer version."""
    database_path = tmp_path / "algolens.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")

    with pytest.raises(UnsupportedSchemaVersionError):
        initialize_database(database_path)


def test_unwritable_database_location_has_clear_error(tmp_path: Path) -> None:
    """A path below a regular file is reported as a database initialization error."""
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_text("blocker", encoding="utf-8")

    with pytest.raises(DatabaseError, match="failed to open"):
        initialize_database(parent_file / "algolens.db")
