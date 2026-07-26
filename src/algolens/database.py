"""SQLite connections and versioned schema migrations for AlgoLens."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal

from algolens.models import (
    AgentRun,
    AgentRunDraft,
    AgentValidationStatus,
    AnalyticsSubmission,
    AuthSession,
    CodeforcesProblem,
    CodeforcesProblemStatistics,
    CodeforcesProblemset,
    CodeforcesSubmission,
    CodeforcesUser,
    CredentialStatus,
    CurrentUser,
    DatabaseInitializationResult,
    DashboardProfile,
    DailyTrainingPlan,
    LearningPace,
    RecommendationProblem,
    ReviewError,
    ReviewErrorDraft,
    ReviewErrorEdit,
    ReviewMemoryRecord,
    ReviewErrorStatus,
    ReviewMessage,
    ReviewMessageDraft,
    ReviewSession,
    ReviewSessionDraft,
    ReviewSessionState,
    SavedDailyPlanItem,
    SubmissionReviewSource,
    ThinkingMode,
    UserAccount,
)

SCHEMA_VERSION = 6


class DatabaseError(RuntimeError):
    """Base class for database initialization failures."""


class UnsupportedSchemaVersionError(DatabaseError):
    """Raised when a database was created by a newer AlgoLens version."""


class DatabaseMigrationError(DatabaseError):
    """Raised when a schema migration cannot be applied atomically."""


@dataclass(frozen=True)
class EncryptedCredentialRecord:
    """Encrypted credential fields returned only to the crypto service."""

    user_id: int
    cf_api_key_ciphertext: bytes
    cf_api_key_nonce: bytes
    cf_api_secret_ciphertext: bytes
    cf_api_secret_nonce: bytes
    deepseek_api_key_ciphertext: bytes
    deepseek_api_key_nonce: bytes
    key_version: int


@dataclass(frozen=True)
class ValidatedSessionRecord:
    """Session lookup result with its verified owner and CSRF digest."""

    session: AuthSession
    current_user: CurrentUser
    csrf_token_hash: bytes


@dataclass(frozen=True)
class UserPasswordRecord:
    """User row plus its Argon2id hash for the authentication service."""

    user: UserAccount
    password_hash: str


_MIGRATION_1 = (
    """
    CREATE TABLE profiles (
        id INTEGER PRIMARY KEY,
        cf_handle TEXT UNIQUE NOT NULL,
        current_rating INTEGER,
        max_rating INTEGER,
        goal_rating INTEGER,
        hint_preference TEXT NOT NULL DEFAULT 'question_first',
        last_synced_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE problems (
        id INTEGER PRIMARY KEY,
        contest_id INTEGER NOT NULL,
        problem_index TEXT NOT NULL,
        name TEXT NOT NULL,
        rating INTEGER,
        tags_json TEXT NOT NULL,
        solved_count INTEGER,
        updated_at TEXT NOT NULL,
        UNIQUE (contest_id, problem_index)
    )
    """,
    """
    CREATE TABLE submissions (
        submission_id INTEGER PRIMARY KEY,
        profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        problem_id INTEGER NOT NULL REFERENCES problems(id) ON DELETE CASCADE,
        verdict TEXT,
        language TEXT,
        passed_test_count INTEGER,
        time_ms INTEGER,
        memory_bytes INTEGER,
        participant_type TEXT,
        submitted_at TEXT NOT NULL,
        synced_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE review_sessions (
        id INTEGER PRIMARY KEY,
        profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        problem_id INTEGER REFERENCES problems(id) ON DELETE SET NULL,
        problem_ref TEXT NOT NULL,
        statement_text TEXT NOT NULL,
        constraints_text TEXT NOT NULL,
        source_code TEXT NOT NULL,
        initial_approach TEXT NOT NULL,
        verdict TEXT,
        current_stage TEXT NOT NULL,
        hint_level INTEGER NOT NULL CHECK (hint_level BETWEEN 0 AND 4),
        stuck_count INTEGER NOT NULL CHECK (stuck_count >= 0),
        status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'abandoned')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE review_messages (
        id INTEGER PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES review_sessions(id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system_event')),
        content TEXT NOT NULL,
        structured_json TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE review_errors (
        id INTEGER PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES review_sessions(id) ON DELETE CASCADE,
        error_type TEXT NOT NULL,
        summary TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        confidence REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
        user_status TEXT NOT NULL CHECK (
            user_status IN ('candidate', 'confirmed', 'rejected', 'edited')
        ),
        user_note TEXT,
        created_at TEXT NOT NULL,
        confirmed_at TEXT
    )
    """,
    """
    CREATE TABLE user_preferences (
        profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (profile_id, key)
    )
    """,
    """
    CREATE TABLE daily_plans (
        id INTEGER PRIMARY KEY,
        profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
        plan_date TEXT NOT NULL,
        problem_id INTEGER REFERENCES problems(id) ON DELETE SET NULL,
        task_type TEXT NOT NULL CHECK (
            task_type IN ('upsolve', 'weak_tag', 'stretch', 'review')
        ),
        reason TEXT NOT NULL,
        status TEXT NOT NULL CHECK (
            status IN ('pending', 'started', 'completed', 'skipped')
        ),
        reflection TEXT,
        created_at TEXT NOT NULL,
        completed_at TEXT
    )
    """,
    """
    CREATE TABLE agent_runs (
        id INTEGER PRIMARY KEY,
        session_id INTEGER REFERENCES review_sessions(id) ON DELETE SET NULL,
        model TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        input_summary_json TEXT NOT NULL,
        raw_output TEXT,
        parsed_output_json TEXT,
        validation_status TEXT NOT NULL CHECK (
            validation_status IN ('passed', 'failed', 'retried')
        ),
        validation_errors_json TEXT,
        latency_ms INTEGER,
        input_tokens INTEGER,
        output_tokens INTEGER,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_submissions_profile ON submissions(profile_id)",
    "CREATE INDEX idx_submissions_problem ON submissions(problem_id)",
    "CREATE INDEX idx_review_sessions_profile ON review_sessions(profile_id)",
    "CREATE INDEX idx_review_messages_session ON review_messages(session_id)",
    "CREATE INDEX idx_review_errors_session ON review_errors(session_id)",
    "CREATE INDEX idx_daily_plans_profile_date ON daily_plans(profile_id, plan_date)",
)

_MIGRATION_2 = (
    """
    CREATE TABLE problemset_cache (
        cache_id INTEGER PRIMARY KEY CHECK (cache_id = 1),
        refreshed_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE problemset_cache_entries (
        problem_id INTEGER PRIMARY KEY REFERENCES problems(id) ON DELETE CASCADE
    )
    """,
)

_MIGRATION_3 = (
    """
    ALTER TABLE review_sessions
    ADD COLUMN thinking_mode TEXT NOT NULL DEFAULT 'fast'
        CHECK (thinking_mode IN ('fast', 'deep'))
    """,
)

_MIGRATION_4 = (
    """
    ALTER TABLE review_sessions
    ADD COLUMN learning_pace TEXT NOT NULL DEFAULT 'guided'
        CHECK (learning_pace IN ('guided', 'fast_locate', 'deep_diagnosis'))
    """,
)

_MIGRATION_5 = (
    "ALTER TABLE submissions ADD COLUMN source_code TEXT",
    "ALTER TABLE submissions ADD COLUMN source_synced_at TEXT",
)

_MIGRATION_6 = (
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL,
        username_normalized TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('active', 'locked', 'disabled')),
        failed_login_count INTEGER NOT NULL DEFAULT 0 CHECK (failed_login_count >= 0),
        locked_until TEXT,
        cf_verified_at TEXT NOT NULL,
        last_login_at TEXT,
        password_changed_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    ALTER TABLE profiles
    ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE RESTRICT
    """,
    """
    CREATE UNIQUE INDEX idx_profiles_user_unique
    ON profiles(user_id) WHERE user_id IS NOT NULL
    """,
    """
    CREATE TABLE user_credentials (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        cf_api_key_ciphertext BLOB NOT NULL,
        cf_api_key_nonce BLOB NOT NULL,
        cf_api_secret_ciphertext BLOB NOT NULL,
        cf_api_secret_nonce BLOB NOT NULL,
        deepseek_api_key_ciphertext BLOB NOT NULL,
        deepseek_api_key_nonce BLOB NOT NULL,
        key_version INTEGER NOT NULL CHECK (key_version >= 1),
        cf_key_fingerprint TEXT UNIQUE NOT NULL,
        cf_key_suffix TEXT NOT NULL,
        cf_verified_at TEXT NOT NULL,
        deepseek_verified_at TEXT,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE auth_sessions (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token_hash BLOB UNIQUE NOT NULL,
        csrf_token_hash BLOB NOT NULL,
        created_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        idle_expires_at TEXT NOT NULL,
        revoked_at TEXT
    )
    """,
    """
    CREATE TABLE auth_attempts (
        id INTEGER PRIMARY KEY,
        username_normalized TEXT,
        source_fingerprint TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('register', 'login', 'recover')),
        outcome TEXT NOT NULL CHECK (
            outcome IN ('success', 'invalid', 'locked', 'rate_limited')
        ),
        created_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_auth_sessions_user ON auth_sessions(user_id)",
    """
    CREATE INDEX idx_auth_attempts_source_action_time
    ON auth_attempts(source_fingerprint, action, created_at)
    """,
    """
    CREATE INDEX idx_auth_attempts_username_action_time
    ON auth_attempts(username_normalized, action, created_at)
    """,
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: _MIGRATION_1,
    2: _MIGRATION_2,
    3: _MIGRATION_3,
    4: _MIGRATION_4,
    5: _MIGRATION_5,
    6: _MIGRATION_6,
}


def connect_database(database_path: str | Path) -> sqlite3.Connection:
    """Open SQLite with foreign keys, bounded waits, and file-backed WAL."""
    path = Path(database_path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        journal_mode = str(
            connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        ).lower()
        if journal_mode != "wal":
            connection.close()
            raise DatabaseError("SQLite WAL mode could not be enabled")
    if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
        connection.close()
        raise DatabaseError("SQLite foreign-key enforcement could not be enabled")
    return connection


def get_schema_version(connection: sqlite3.Connection) -> int:
    """Return the schema version recorded by SQLite."""
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def migrate_database(connection: sqlite3.Connection) -> tuple[int, ...]:
    """Apply all pending migrations atomically, returning applied versions."""
    current_version = get_schema_version(connection)
    if current_version > SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"database schema version {current_version} is newer than supported "
            f"version {SCHEMA_VERSION}"
        )

    applied_versions: list[int] = []
    for target_version in range(current_version + 1, SCHEMA_VERSION + 1):
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in _MIGRATIONS[target_version]:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {target_version}")
            connection.commit()
        except sqlite3.Error as exc:
            connection.rollback()
            raise DatabaseMigrationError(
                f"failed to apply database migration {target_version}"
            ) from exc
        applied_versions.append(target_version)

    return tuple(applied_versions)


def initialize_database(database_path: str | Path) -> DatabaseInitializationResult:
    """Create or upgrade a database and return its resulting schema state."""
    try:
        connection = connect_database(database_path)
    except (OSError, sqlite3.Error) as exc:
        raise DatabaseError("failed to open the local database") from exc
    try:
        applied_versions = migrate_database(connection)
        return DatabaseInitializationResult(
            schema_version=get_schema_version(connection),
            applied_versions=applied_versions,
        )
    finally:
        connection.close()


def inspect_unowned_private_records(
    connection: sqlite3.Connection,
) -> dict[str, int]:
    """Count legacy private records that still lack an explicit user owner."""
    counts: dict[str, int] = {}
    counts["profiles"] = int(
        connection.execute(
            "SELECT COUNT(*) FROM profiles WHERE user_id IS NULL"
        ).fetchone()[0]
    )
    for table in ("submissions", "review_sessions", "user_preferences", "daily_plans"):
        counts[table] = int(
            connection.execute(
                f"""
                SELECT COUNT(*) FROM {table} AS private_row
                JOIN profiles AS profile ON profile.id = private_row.profile_id
                WHERE profile.user_id IS NULL
                """
            ).fetchone()[0]
        )
    counts["review_messages"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM review_messages AS message
            JOIN review_sessions AS session ON session.id = message.session_id
            JOIN profiles AS profile ON profile.id = session.profile_id
            WHERE profile.user_id IS NULL
            """
        ).fetchone()[0]
    )
    counts["review_errors"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM review_errors AS error
            JOIN review_sessions AS session ON session.id = error.session_id
            JOIN profiles AS profile ON profile.id = session.profile_id
            WHERE profile.user_id IS NULL
            """
        ).fetchone()[0]
    )
    counts["agent_runs"] = int(
        connection.execute(
            """
            SELECT COUNT(*) FROM agent_runs AS run
            JOIN review_sessions AS session ON session.id = run.session_id
            JOIN profiles AS profile ON profile.id = session.profile_id
            WHERE run.session_id IS NOT NULL AND profile.user_id IS NULL
            """
        ).fetchone()[0]
    )
    return counts


def has_registered_users(database_path: str | Path) -> bool:
    """Return whether a migrated database contains any login identities."""
    connection = connect_database(database_path)
    try:
        return (
            int(connection.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            > 0
        )
    finally:
        connection.close()


class UserRepository:
    """Persist login identities without exposing hashes outside auth code."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(
        self,
        *,
        username: str,
        password_hash: str,
        cf_verified_at: datetime,
        created_at: datetime,
    ) -> UserAccount:
        """Create a canonical, case-insensitively unique user."""
        normalized = username.casefold()
        timestamp = _to_utc_iso(created_at)
        cursor = self._connection.execute(
            """
            INSERT INTO users (
                username, username_normalized, password_hash, status,
                failed_login_count, cf_verified_at, password_changed_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, 'active', 0, ?, ?, ?, ?)
            """,
            (
                username,
                normalized,
                password_hash,
                _to_utc_iso(cf_verified_at),
                timestamp,
                timestamp,
                timestamp,
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get(self, user_id: int) -> UserAccount | None:
        """Return a user by internal ID."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        row = self._connection.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        return _user_account_from_row(row) if row is not None else None

    def get_by_username(self, username: str) -> UserAccount | None:
        """Return a user using case-insensitive canonical Handle matching."""
        row = self._connection.execute(
            "SELECT * FROM users WHERE username_normalized = ?",
            (username.strip().casefold(),),
        ).fetchone()
        return _user_account_from_row(row) if row is not None else None

    def get_password_record(self, username: str) -> UserPasswordRecord | None:
        """Return one login verifier record to the authentication service."""
        row = self._connection.execute(
            "SELECT * FROM users WHERE username_normalized = ?",
            (username.strip().casefold(),),
        ).fetchone()
        if row is None:
            return None
        return UserPasswordRecord(
            user=_user_account_from_row(row),
            password_hash=str(row["password_hash"]),
        )

    def get_password_record_by_id(
        self, user_id: int
    ) -> UserPasswordRecord | None:
        """Return one verifier record for a sensitive account operation."""
        row = self._connection.execute(
            "SELECT * FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return None
        return UserPasswordRecord(
            user=_user_account_from_row(row),
            password_hash=str(row["password_hash"]),
        )

    def record_failed_login(
        self,
        user_id: int,
        *,
        failed_login_count: int,
        locked_until: datetime | None,
        updated_at: datetime,
    ) -> UserAccount:
        """Persist bounded account lockout state after a failed password."""
        cursor = self._connection.execute(
            """
            UPDATE users
            SET failed_login_count = ?, locked_until = ?,
                status = CASE WHEN ? IS NULL THEN 'active' ELSE 'locked' END,
                updated_at = ?
            WHERE id = ? AND status != 'disabled'
            """,
            (
                failed_login_count,
                _to_utc_iso(locked_until) if locked_until is not None else None,
                "locked" if locked_until is not None else None,
                _to_utc_iso(updated_at),
                user_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("user was not available for login")
        return self._require(user_id)

    def record_login_success(
        self,
        user_id: int,
        logged_in_at: datetime,
    ) -> UserAccount:
        """Clear transient lockout state after successful authentication."""
        cursor = self._connection.execute(
            """
            UPDATE users
            SET failed_login_count = 0, locked_until = NULL, status = 'active',
                last_login_at = ?, updated_at = ?
            WHERE id = ? AND status != 'disabled'
            """,
            (_to_utc_iso(logged_in_at), _to_utc_iso(logged_in_at), user_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("user was not available for login")
        return self._require(user_id)

    def update_password(
        self,
        user_id: int,
        password_hash: str,
        changed_at: datetime,
    ) -> UserAccount:
        """Replace an Argon2id hash after verified account recovery."""
        cursor = self._connection.execute(
            """
            UPDATE users
            SET password_hash = ?, password_changed_at = ?,
                failed_login_count = 0, locked_until = NULL,
                status = 'active', updated_at = ?
            WHERE id = ? AND status != 'disabled'
            """,
            (
                password_hash,
                _to_utc_iso(changed_at),
                _to_utc_iso(changed_at),
                user_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("user was not available for password recovery")
        return self._require(user_id)

    def upgrade_password_hash(
        self,
        user_id: int,
        password_hash: str,
        updated_at: datetime,
    ) -> None:
        """Upgrade Argon2 parameters without changing password-change history."""
        cursor = self._connection.execute(
            """
            UPDATE users SET password_hash = ?, updated_at = ?
            WHERE id = ? AND status != 'disabled'
            """,
            (password_hash, _to_utc_iso(updated_at), user_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("user password hash could not be upgraded")

    def _require(self, user_id: int) -> UserAccount:
        user = self.get(user_id)
        if user is None:
            raise DatabaseError("user was not found")
        return user


class CredentialRepository:
    """Persist only encrypted per-user external API credentials."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def upsert(
        self,
        record: EncryptedCredentialRecord,
        *,
        cf_key_fingerprint: str,
        cf_key_suffix: str,
        cf_verified_at: datetime,
        deepseek_verified_at: datetime | None,
        updated_at: datetime,
    ) -> None:
        """Create or rotate all encrypted credential fields atomically."""
        self._connection.execute(
            """
            INSERT INTO user_credentials (
                user_id, cf_api_key_ciphertext, cf_api_key_nonce,
                cf_api_secret_ciphertext, cf_api_secret_nonce,
                deepseek_api_key_ciphertext, deepseek_api_key_nonce,
                key_version, cf_key_fingerprint, cf_key_suffix,
                cf_verified_at, deepseek_verified_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                cf_api_key_ciphertext = excluded.cf_api_key_ciphertext,
                cf_api_key_nonce = excluded.cf_api_key_nonce,
                cf_api_secret_ciphertext = excluded.cf_api_secret_ciphertext,
                cf_api_secret_nonce = excluded.cf_api_secret_nonce,
                deepseek_api_key_ciphertext = excluded.deepseek_api_key_ciphertext,
                deepseek_api_key_nonce = excluded.deepseek_api_key_nonce,
                key_version = excluded.key_version,
                cf_key_fingerprint = excluded.cf_key_fingerprint,
                cf_key_suffix = excluded.cf_key_suffix,
                cf_verified_at = excluded.cf_verified_at,
                deepseek_verified_at = excluded.deepseek_verified_at,
                updated_at = excluded.updated_at
            """,
            (
                record.user_id,
                record.cf_api_key_ciphertext,
                record.cf_api_key_nonce,
                record.cf_api_secret_ciphertext,
                record.cf_api_secret_nonce,
                record.deepseek_api_key_ciphertext,
                record.deepseek_api_key_nonce,
                record.key_version,
                cf_key_fingerprint,
                cf_key_suffix,
                _to_utc_iso(cf_verified_at),
                (
                    _to_utc_iso(deepseek_verified_at)
                    if deepseek_verified_at is not None
                    else None
                ),
                _to_utc_iso(updated_at),
            ),
        )

    def get_encrypted(self, user_id: int) -> EncryptedCredentialRecord | None:
        """Return ciphertext fields for one owner."""
        row = self._connection.execute(
            "SELECT * FROM user_credentials WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            return None
        return EncryptedCredentialRecord(
            user_id=int(row["user_id"]),
            cf_api_key_ciphertext=bytes(row["cf_api_key_ciphertext"]),
            cf_api_key_nonce=bytes(row["cf_api_key_nonce"]),
            cf_api_secret_ciphertext=bytes(row["cf_api_secret_ciphertext"]),
            cf_api_secret_nonce=bytes(row["cf_api_secret_nonce"]),
            deepseek_api_key_ciphertext=bytes(
                row["deepseek_api_key_ciphertext"]
            ),
            deepseek_api_key_nonce=bytes(row["deepseek_api_key_nonce"]),
            key_version=int(row["key_version"]),
        )

    def get_status(self, user_id: int) -> CredentialStatus | None:
        """Return browser-safe credential configuration metadata."""
        row = self._connection.execute(
            """
            SELECT user_id, cf_key_suffix, cf_verified_at,
                   deepseek_verified_at, key_version, updated_at
            FROM user_credentials WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        return CredentialStatus(
            user_id=row["user_id"],
            cf_configured=True,
            deepseek_configured=True,
            cf_key_suffix=row["cf_key_suffix"],
            cf_verified_at=_parse_utc_iso(row["cf_verified_at"]),
            deepseek_verified_at=_parse_utc_iso(row["deepseek_verified_at"]),
            key_version=row["key_version"],
            updated_at=_require_utc_iso(row["updated_at"]),
        )

    def delete(self, user_id: int) -> bool:
        """Delete one user's credential ciphertext."""
        cursor = self._connection.execute(
            "DELETE FROM user_credentials WHERE user_id = ?", (user_id,)
        )
        return cursor.rowcount == 1


class AuthSessionRepository:
    """Persist only session and CSRF token digests."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(
        self,
        *,
        user_id: int,
        token_hash: bytes,
        csrf_token_hash: bytes,
        created_at: datetime,
        expires_at: datetime,
        idle_expires_at: datetime,
    ) -> AuthSession:
        """Create one revocable login session."""
        timestamp = _to_utc_iso(created_at)
        cursor = self._connection.execute(
            """
            INSERT INTO auth_sessions (
                user_id, token_hash, csrf_token_hash, created_at,
                last_seen_at, expires_at, idle_expires_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                token_hash,
                csrf_token_hash,
                timestamp,
                timestamp,
                _to_utc_iso(expires_at),
                _to_utc_iso(idle_expires_at),
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get_validated(
        self, token_hash: bytes
    ) -> ValidatedSessionRecord | None:
        """Load a session joined to its unique owned profile."""
        row = self._connection.execute(
            """
            SELECT session.*, user.username, user.status AS user_status,
                   profile.id AS profile_id
            FROM auth_sessions AS session
            JOIN users AS user ON user.id = session.user_id
            JOIN profiles AS profile ON profile.user_id = user.id
            WHERE session.token_hash = ? AND user.status = 'active'
            """,
            (token_hash,),
        ).fetchone()
        if row is None:
            return None
        return ValidatedSessionRecord(
            session=_auth_session_from_row(row),
            current_user=CurrentUser(
                user_id=row["user_id"],
                profile_id=row["profile_id"],
                username=row["username"],
            ),
            csrf_token_hash=bytes(row["csrf_token_hash"]),
        )

    def touch(
        self,
        session_id: int,
        *,
        last_seen_at: datetime,
        idle_expires_at: datetime,
    ) -> None:
        """Advance activity timestamps without changing absolute expiry."""
        cursor = self._connection.execute(
            """
            UPDATE auth_sessions
            SET last_seen_at = ?, idle_expires_at = ?
            WHERE id = ? AND revoked_at IS NULL
            """,
            (
                _to_utc_iso(last_seen_at),
                _to_utc_iso(idle_expires_at),
                session_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("active auth session was not found")

    def revoke_by_hash(self, token_hash: bytes, revoked_at: datetime) -> bool:
        """Revoke one browser session by its token digest."""
        cursor = self._connection.execute(
            """
            UPDATE auth_sessions SET revoked_at = ?
            WHERE token_hash = ? AND revoked_at IS NULL
            """,
            (_to_utc_iso(revoked_at), token_hash),
        )
        return cursor.rowcount == 1

    def rotate_csrf(self, session_id: int, csrf_token_hash: bytes) -> None:
        """Replace the CSRF digest so a consumed token cannot be replayed."""
        cursor = self._connection.execute(
            """
            UPDATE auth_sessions SET csrf_token_hash = ?
            WHERE id = ? AND revoked_at IS NULL
            """,
            (csrf_token_hash, session_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("active auth session was not found")

    def revoke_all_for_user(self, user_id: int, revoked_at: datetime) -> int:
        """Revoke every active session after a sensitive account change."""
        cursor = self._connection.execute(
            """
            UPDATE auth_sessions SET revoked_at = ?
            WHERE user_id = ? AND revoked_at IS NULL
            """,
            (_to_utc_iso(revoked_at), user_id),
        )
        return int(cursor.rowcount)

    def get(self, session_id: int) -> AuthSession | None:
        """Return one session without its raw token."""
        row = self._connection.execute(
            "SELECT * FROM auth_sessions WHERE id = ?", (session_id,)
        ).fetchone()
        return _auth_session_from_row(row) if row is not None else None

    def _require(self, session_id: int) -> AuthSession:
        session = self.get(session_id)
        if session is None:
            raise DatabaseError("auth session was not found")
        return session


class AuthAttemptRepository:
    """Persist bounded, non-secret authentication audit events."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(
        self,
        *,
        username_normalized: str | None,
        source_fingerprint: str,
        action: Literal["register", "login", "recover"],
        outcome: Literal["success", "invalid", "locked", "rate_limited"],
        created_at: datetime,
    ) -> None:
        """Append one authentication outcome without raw IP or password."""
        self._connection.execute(
            """
            INSERT INTO auth_attempts (
                username_normalized, source_fingerprint, action, outcome,
                created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                username_normalized,
                source_fingerprint,
                action,
                outcome,
                _to_utc_iso(created_at),
            ),
        )

    def count_since(
        self,
        *,
        source_fingerprint: str,
        action: Literal["register", "login", "recover"],
        since: datetime,
    ) -> int:
        """Count recent attempts for a privacy-preserving source digest."""
        return int(
            self._connection.execute(
                """
                SELECT COUNT(*) FROM auth_attempts
                WHERE source_fingerprint = ? AND action = ? AND created_at >= ?
                """,
                (source_fingerprint, action, _to_utc_iso(since)),
            ).fetchone()[0]
        )

    def delete_before(self, cutoff: datetime) -> int:
        """Delete expired audit rows to prevent unbounded growth."""
        cursor = self._connection.execute(
            "DELETE FROM auth_attempts WHERE created_at < ?",
            (_to_utc_iso(cutoff),),
        )
        return int(cursor.rowcount)


class ProfileRepository:
    """Persist Codeforces profile facts using a caller-managed transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def upsert(self, user: CodeforcesUser, synced_at: datetime) -> int:
        """Create or refresh a profile without overwriting local preferences."""
        timestamp = _to_utc_iso(synced_at)
        self._connection.execute(
            """
            INSERT INTO profiles (
                cf_handle, current_rating, max_rating, last_synced_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cf_handle) DO UPDATE SET
                current_rating = COALESCE(excluded.current_rating, current_rating),
                max_rating = COALESCE(excluded.max_rating, max_rating),
                last_synced_at = excluded.last_synced_at,
                updated_at = excluded.updated_at
            """,
            (
                user.handle,
                user.rating,
                user.max_rating,
                timestamp,
                timestamp,
                timestamp,
            ),
        )
        row = self._connection.execute(
            "SELECT id FROM profiles WHERE cf_handle = ?", (user.handle,)
        ).fetchone()
        if row is None:
            raise DatabaseError("profile upsert did not return a persisted row")
        return int(row["id"])

    def create_for_user(
        self,
        user_id: int,
        user: CodeforcesUser,
        created_at: datetime,
    ) -> int:
        """Create the one profile owned by an authenticated user."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        timestamp = _to_utc_iso(created_at)
        existing = self._connection.execute(
            """
            SELECT id, user_id FROM profiles
            WHERE cf_handle = ? COLLATE NOCASE OR user_id = ?
            """,
            (user.handle, user_id),
        ).fetchone()
        if existing is not None:
            if existing["user_id"] == user_id:
                return int(existing["id"])
            if existing["user_id"] is None:
                self._connection.execute(
                    """
                    UPDATE profiles
                    SET user_id = ?, cf_handle = ?,
                        current_rating = COALESCE(?, current_rating),
                        max_rating = COALESCE(?, max_rating),
                        updated_at = ?
                    WHERE id = ? AND user_id IS NULL
                    """,
                    (
                        user_id,
                        user.handle,
                        user.rating,
                        user.max_rating,
                        timestamp,
                        existing["id"],
                    ),
                )
                return int(existing["id"])
            raise DatabaseError("Codeforces Handle already belongs to another user")
        cursor = self._connection.execute(
            """
            INSERT INTO profiles (
                user_id, cf_handle, current_rating, max_rating,
                last_synced_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                user_id,
                user.handle,
                user.rating,
                user.max_rating,
                timestamp,
                timestamp,
            ),
        )
        return int(cursor.lastrowid)

    def get_for_user(self, user_id: int) -> DashboardProfile | None:
        """Return the profile owned by one authenticated user."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        row = self._connection.execute(
            """
            SELECT id, cf_handle, current_rating, last_synced_at
            FROM profiles WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        return DashboardProfile(
            id=row["id"],
            cf_handle=row["cf_handle"],
            current_rating=row["current_rating"],
            last_synced_at=_parse_utc_iso(row["last_synced_at"]),
        )

    def update_owned(
        self,
        user_id: int,
        user: CodeforcesUser,
        synced_at: datetime,
    ) -> int:
        """Refresh only the profile proven to belong to ``user_id``."""
        timestamp = _to_utc_iso(synced_at)
        cursor = self._connection.execute(
            """
            UPDATE profiles
            SET cf_handle = ?, current_rating = COALESCE(?, current_rating),
                max_rating = COALESCE(?, max_rating),
                last_synced_at = ?, updated_at = ?
            WHERE user_id = ? AND lower(cf_handle) = lower(?)
            """,
            (
                user.handle,
                user.rating,
                user.max_rating,
                timestamp,
                timestamp,
                user_id,
                user.handle,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("authenticated profile ownership check failed")
        row = self._connection.execute(
            "SELECT id FROM profiles WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is None:
            raise DatabaseError("authenticated profile was not found")
        return int(row["id"])


class UserPreferenceRepository:
    """Persist validated profile defaults without changing historical sessions."""

    _THINKING_MODE_KEY = "default_thinking_mode"
    _LEARNING_PACE_KEY = "default_learning_pace"

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get_thinking_mode(self, profile_id: int) -> ThinkingMode:
        """Return the saved default thinking mode, or ``fast`` when absent."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        row = self._connection.execute(
            """
            SELECT value_json FROM user_preferences
            WHERE profile_id = ? AND key = ?
            """,
            (profile_id, self._THINKING_MODE_KEY),
        ).fetchone()
        if row is None:
            return "fast"
        try:
            value = _load_required_json(row["value_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("thinking mode preference is invalid") from exc
        if value == "fast":
            return "fast"
        if value == "deep":
            return "deep"
        raise DatabaseError("thinking mode preference is invalid")

    def get_learning_pace(self, profile_id: int) -> LearningPace:
        """Return the saved default learning pace, or ``guided`` when absent."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        row = self._connection.execute(
            """
            SELECT value_json FROM user_preferences
            WHERE profile_id = ? AND key = ?
            """,
            (profile_id, self._LEARNING_PACE_KEY),
        ).fetchone()
        if row is None:
            return "guided"
        try:
            value = _load_required_json(row["value_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("learning pace preference is invalid") from exc
        if value in {"guided", "fast_locate", "deep_diagnosis"}:
            return value
        raise DatabaseError("learning pace preference is invalid")

    def set_thinking_mode(
        self,
        profile_id: int,
        thinking_mode: ThinkingMode,
        updated_at: datetime,
    ) -> None:
        """Upsert the default thinking mode for future review sessions."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        if thinking_mode not in {"fast", "deep"}:
            raise ValueError("thinking_mode must be fast or deep")
        self._connection.execute(
            """
            INSERT INTO user_preferences (profile_id, key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(profile_id, key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (
                profile_id,
                self._THINKING_MODE_KEY,
                _dump_json(thinking_mode),
                _to_utc_iso(updated_at),
            ),
        )

    def set_learning_pace(
        self,
        profile_id: int,
        learning_pace: LearningPace,
        updated_at: datetime,
    ) -> None:
        """Upsert the default learning pace for future review sessions."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        if learning_pace not in {"guided", "fast_locate", "deep_diagnosis"}:
            raise ValueError("learning_pace is invalid")
        self._connection.execute(
            """
            INSERT INTO user_preferences (profile_id, key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(profile_id, key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (
                profile_id,
                self._LEARNING_PACE_KEY,
                _dump_json(learning_pace),
                _to_utc_iso(updated_at),
            ),
        )


class ProblemRepository:
    """Persist Codeforces problems using their contest/index identity."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def upsert(
        self,
        problem: CodeforcesProblem,
        updated_at: datetime,
        *,
        solved_count: int | None = None,
    ) -> int:
        """Create or refresh a problem while tolerating optional API fields."""
        timestamp = _to_utc_iso(updated_at)
        tags_json = json.dumps(
            problem.tags, ensure_ascii=False, separators=(",", ":")
        )
        tags_were_provided = "tags" in problem.model_fields_set
        self._connection.execute(
            """
            INSERT INTO problems (
                contest_id, problem_index, name, rating, tags_json, solved_count,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(contest_id, problem_index) DO UPDATE SET
                name = excluded.name,
                rating = COALESCE(excluded.rating, rating),
                tags_json = CASE WHEN ? THEN excluded.tags_json ELSE tags_json END,
                solved_count = COALESCE(excluded.solved_count, solved_count),
                updated_at = excluded.updated_at
            """,
            (
                problem.contest_id,
                problem.index,
                problem.name,
                problem.rating,
                tags_json,
                solved_count,
                timestamp,
                tags_were_provided,
            ),
        )
        row = self._connection.execute(
            """
            SELECT id FROM problems
            WHERE contest_id = ? AND problem_index = ?
            """,
            (problem.contest_id, problem.index),
        ).fetchone()
        if row is None:
            raise DatabaseError("problem upsert did not return a persisted row")
        return int(row["id"])

    def get_tags(self, problem_id: int) -> tuple[str, ...]:
        """Return validated tags for one local problem, or an empty tuple if absent."""
        if problem_id <= 0:
            raise ValueError("problem_id must be positive")
        row = self._connection.execute(
            "SELECT tags_json FROM problems WHERE id = ?",
            (problem_id,),
        ).fetchone()
        if row is None:
            return ()
        try:
            tags = json.loads(row["tags_json"])
            if not isinstance(tags, list) or not all(
                isinstance(tag, str) for tag in tags
            ):
                raise TypeError("problem tags must be a list of strings")
            return tuple(tags)
        except (TypeError, json.JSONDecodeError) as exc:
            raise DatabaseError("problem tags data is invalid") from exc


class ProblemsetCacheRepository:
    """Persist and restore one normalized Codeforces problemset snapshot."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get_refreshed_at(self) -> datetime | None:
        """Return the snapshot time, or ``None`` when no cache exists yet."""
        row = self._connection.execute(
            "SELECT refreshed_at FROM problemset_cache WHERE cache_id = 1"
        ).fetchone()
        if row is None:
            return None
        try:
            refreshed_at = datetime.fromisoformat(
                str(row["refreshed_at"]).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise DatabaseError("problemset cache has an invalid refresh time") from exc
        if refreshed_at.tzinfo is None or refreshed_at.utcoffset() is None:
            raise DatabaseError("problemset cache refresh time must include timezone")
        return refreshed_at.astimezone(timezone.utc)

    def load(self) -> CodeforcesProblemset | None:
        """Load the exact cached problemset, or ``None`` before its first refresh."""
        if self.get_refreshed_at() is None:
            return None
        rows = self._connection.execute(
            """
            SELECT p.contest_id, p.problem_index, p.name, p.rating, p.tags_json,
                   p.solved_count
            FROM problemset_cache_entries AS cache_entry
            JOIN problems AS p ON p.id = cache_entry.problem_id
            ORDER BY p.contest_id, p.problem_index
            """
        ).fetchall()
        try:
            problems = [
                CodeforcesProblem(
                    contestId=row["contest_id"],
                    index=row["problem_index"],
                    name=row["name"],
                    rating=row["rating"],
                    tags=json.loads(row["tags_json"]),
                )
                for row in rows
            ]
            statistics = [
                CodeforcesProblemStatistics(
                    contestId=row["contest_id"],
                    index=row["problem_index"],
                    solvedCount=_require_solved_count(row["solved_count"]),
                )
                for row in rows
            ]
            return CodeforcesProblemset(
                problems=problems,
                problemStatistics=statistics,
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("problemset cache data is invalid") from exc

    def replace(
        self, problemset: CodeforcesProblemset, refreshed_at: datetime
    ) -> None:
        """Atomically replace the cached snapshot within a caller-managed transaction."""
        timestamp = _to_utc_iso(refreshed_at)
        solved_counts = {
            (statistic.contest_id, statistic.index): statistic.solved_count
            for statistic in problemset.problem_statistics
        }
        problem_repository = ProblemRepository(self._connection)
        cached_problem_ids: list[int] = []
        for problem in problemset.problems:
            problem_key = (problem.contest_id, problem.index)
            if problem_key not in solved_counts:
                raise DatabaseError(
                    "problemset cache cannot store a problem without solved statistics"
                )
            cached_problem_ids.append(
                problem_repository.upsert(
                    problem,
                    refreshed_at,
                    solved_count=solved_counts[problem_key],
                )
            )

        self._connection.execute("DELETE FROM problemset_cache_entries")
        self._connection.executemany(
            "INSERT INTO problemset_cache_entries (problem_id) VALUES (?)",
            ((problem_id,) for problem_id in cached_problem_ids),
        )
        self._connection.execute(
            """
            INSERT INTO problemset_cache (cache_id, refreshed_at)
            VALUES (1, ?)
            ON CONFLICT(cache_id) DO UPDATE SET refreshed_at = excluded.refreshed_at
            """,
            (timestamp,),
        )


class DailyPlanRepository:
    """Persist one profile's generated daily plan in a caller-managed transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def replace(
        self,
        profile_id: int,
        plan: DailyTrainingPlan,
        created_at: datetime,
    ) -> None:
        """Replace all generated items for one profile and local calendar date."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        timestamp = _to_utc_iso(created_at)
        plan_date = plan.plan_date.isoformat()
        self._connection.execute(
            "DELETE FROM daily_plans WHERE profile_id = ? AND plan_date = ?",
            (profile_id, plan_date),
        )

        for item in plan.items:
            problem_id = self._find_problem_id(
                item.problem.contest_id, item.problem.problem_index
            )
            self._connection.execute(
                """
                INSERT INTO daily_plans (
                    profile_id, plan_date, problem_id, task_type, reason, status,
                    created_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    profile_id,
                    plan_date,
                    problem_id,
                    item.task_type,
                    item.reason,
                    timestamp,
                ),
            )

    def _find_problem_id(self, contest_id: int, problem_index: str) -> int:
        """Return an existing normalized problem ID required by the plan table."""
        row = self._connection.execute(
            """
            SELECT id FROM problems
            WHERE contest_id = ? AND problem_index = ?
            """,
            (contest_id, problem_index),
        ).fetchone()
        if row is None:
            raise DatabaseError(
                "daily plan references a problem missing from the local cache"
            )
        return int(row["id"])


class DashboardRepository:
    """Read dashboard facts and update saved daily-plan status."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get_latest_profile(self) -> DashboardProfile | None:
        """Return the most recently synchronized local profile, if one exists."""
        row = self._connection.execute(
            """
            SELECT id, cf_handle, current_rating, last_synced_at
            FROM profiles
            ORDER BY last_synced_at IS NULL, last_synced_at DESC, updated_at DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        return DashboardProfile(
            id=row["id"],
            cf_handle=row["cf_handle"],
            current_rating=row["current_rating"],
            last_synced_at=_parse_utc_iso(row["last_synced_at"]),
        )

    def get_profile(self, profile_id: int) -> DashboardProfile | None:
        """Return one explicitly scoped profile."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        row = self._connection.execute(
            """
            SELECT id, cf_handle, current_rating, last_synced_at
            FROM profiles WHERE id = ?
            """,
            (profile_id,),
        ).fetchone()
        if row is None:
            return None
        return DashboardProfile(
            id=row["id"],
            cf_handle=row["cf_handle"],
            current_rating=row["current_rating"],
            last_synced_at=_parse_utc_iso(row["last_synced_at"]),
        )

    def list_analytics_submissions(self, profile_id: int) -> tuple[AnalyticsSubmission, ...]:
        """Return normalized submission facts for deterministic analytics."""
        rows = self._connection.execute(
            """
            SELECT s.submission_id, p.contest_id, p.problem_index, p.name,
                   s.verdict, p.rating, p.tags_json, s.submitted_at
            FROM submissions AS s
            JOIN problems AS p ON p.id = s.problem_id
            WHERE s.profile_id = ?
            ORDER BY s.submitted_at DESC, s.submission_id DESC
            """,
            (profile_id,),
        ).fetchall()
        try:
            return tuple(
                AnalyticsSubmission(
                    submission_id=row["submission_id"],
                    contest_id=row["contest_id"],
                    problem_index=row["problem_index"],
                    problem_name=row["name"],
                    verdict=row["verdict"],
                    rating=row["rating"],
                    tags=tuple(json.loads(row["tags_json"])),
                    submitted_at=_require_utc_iso(row["submitted_at"]),
                )
                for row in rows
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("dashboard submission data is invalid") from exc

    def list_daily_plan_items(
        self, profile_id: int, plan_date: date
    ) -> tuple[SavedDailyPlanItem, ...]:
        """Return saved tasks for one profile and local calendar date."""
        rows = self._connection.execute(
            """
            SELECT plan.id, plan.task_type, plan.reason, plan.status,
                   plan.completed_at, p.contest_id, p.problem_index, p.name,
                   p.rating, p.tags_json, p.solved_count
            FROM daily_plans AS plan
            LEFT JOIN problems AS p ON p.id = plan.problem_id
            WHERE plan.profile_id = ? AND plan.plan_date = ?
            ORDER BY plan.id
            """,
            (profile_id, plan_date.isoformat()),
        ).fetchall()
        try:
            return tuple(
                SavedDailyPlanItem(
                    id=row["id"],
                    task_type=row["task_type"],
                    problem=(
                        RecommendationProblem(
                            contest_id=row["contest_id"],
                            problem_index=row["problem_index"],
                            name=row["name"],
                            rating=row["rating"],
                            tags=tuple(json.loads(row["tags_json"])),
                            solved_count=row["solved_count"],
                        )
                        if row["contest_id"] is not None
                        else None
                    ),
                    reason=row["reason"],
                    status=row["status"],
                    completed_at=_parse_utc_iso(row["completed_at"]),
                )
                for row in rows
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("daily plan data is invalid") from exc

    def update_daily_plan_status(
        self,
        item_id: int,
        status: Literal["completed", "skipped"],
        updated_at: datetime,
        *,
        profile_id: int | None = None,
    ) -> None:
        """Mark one saved item completed or skipped without executing user code."""
        if item_id <= 0:
            raise ValueError("item_id must be positive")
        timestamp = _to_utc_iso(updated_at)
        if profile_id is None:
            cursor = self._connection.execute(
                """
                UPDATE daily_plans
                SET status = ?,
                    completed_at = CASE WHEN ? = 'completed' THEN ? ELSE NULL END
                WHERE id = ?
                """,
                (status, status, timestamp, item_id),
            )
        else:
            cursor = self._connection.execute(
                """
                UPDATE daily_plans
                SET status = ?,
                    completed_at = CASE WHEN ? = 'completed' THEN ? ELSE NULL END
                WHERE id = ? AND profile_id = ?
                """,
                (status, status, timestamp, item_id, profile_id),
            )
        if cursor.rowcount != 1:
            raise DatabaseError("daily plan item was not found")


class ReviewSessionRepository:
    """Create and restore guided-review sessions using validated domain models."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(
        self,
        profile_id: int,
        draft: ReviewSessionDraft,
        created_at: datetime,
    ) -> ReviewSession:
        """Persist a new active session with the documented initial progress state."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        timestamp = _to_utc_iso(created_at)
        cursor = self._connection.execute(
            """
            INSERT INTO review_sessions (
                profile_id, problem_id, problem_ref, statement_text,
                constraints_text, source_code, initial_approach, verdict,
                learning_pace, thinking_mode, current_stage, hint_level,
                stuck_count, status,
                created_at, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '理解题意', 0, 0, 'active', ?, ?
            )
            """,
            (
                profile_id,
                draft.problem_id,
                draft.problem_ref,
                draft.statement_text,
                draft.constraints_text,
                draft.source_code,
                draft.initial_approach,
                draft.verdict,
                draft.learning_pace,
                draft.thinking_mode,
                timestamp,
                timestamp,
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get(
        self,
        session_id: int,
        profile_id: int | None = None,
    ) -> ReviewSession | None:
        """Return one persisted session, or ``None`` when it does not exist."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if profile_id is None:
            row = self._connection.execute(
                "SELECT * FROM review_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        else:
            row = self._connection.execute(
                """
                SELECT * FROM review_sessions
                WHERE id = ? AND profile_id = ?
                """,
                (session_id, profile_id),
            ).fetchone()
        return _review_session_from_row(row) if row is not None else None

    def get_latest_active(self, profile_id: int) -> ReviewSession | None:
        """Restore the profile's most recently updated active session after refresh."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        row = self._connection.execute(
            """
            SELECT * FROM review_sessions
            WHERE profile_id = ? AND status = 'active'
            ORDER BY updated_at DESC, id DESC
            LIMIT 1
            """,
            (profile_id,),
        ).fetchone()
        return _review_session_from_row(row) if row is not None else None

    def update_state(
        self,
        session_id: int,
        state: ReviewSessionState,
        updated_at: datetime,
    ) -> ReviewSession:
        """Save the current tutoring stage, hint progress, and lifecycle status."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        timestamp = _to_utc_iso(updated_at)
        cursor = self._connection.execute(
            """
            UPDATE review_sessions
            SET current_stage = ?, hint_level = ?, stuck_count = ?, status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                state.current_stage,
                state.hint_level,
                state.stuck_count,
                state.status,
                timestamp,
                session_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("review session was not found")
        return self._require(session_id)

    def update_thinking_mode(
        self,
        session_id: int,
        thinking_mode: ThinkingMode,
        updated_at: datetime,
    ) -> ReviewSession:
        """Change the model mode of an active session for subsequent calls."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if thinking_mode not in {"fast", "deep"}:
            raise ValueError("thinking_mode must be fast or deep")
        cursor = self._connection.execute(
            """
            UPDATE review_sessions
            SET thinking_mode = ?, updated_at = ?
            WHERE id = ? AND status = 'active'
            """,
            (thinking_mode, _to_utc_iso(updated_at), session_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("active review session was not found")
        return self._require(session_id)

    def update_learning_pace(
        self,
        session_id: int,
        learning_pace: LearningPace,
        updated_at: datetime,
    ) -> ReviewSession:
        """Change an active session's tutoring behavior for subsequent calls."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if learning_pace not in {"guided", "fast_locate", "deep_diagnosis"}:
            raise ValueError("learning_pace is invalid")
        cursor = self._connection.execute(
            """
            UPDATE review_sessions
            SET learning_pace = ?, updated_at = ?
            WHERE id = ? AND status = 'active'
            """,
            (learning_pace, _to_utc_iso(updated_at), session_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("active review session was not found")
        return self._require(session_id)

    def _require(self, session_id: int) -> ReviewSession:
        session = self.get(session_id)
        if session is None:
            raise DatabaseError("review session was not found")
        return session


class ReviewMessageRepository:
    """Append and restore ordered messages for one review session."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(
        self,
        session_id: int,
        draft: ReviewMessageDraft,
        created_at: datetime,
    ) -> ReviewMessage:
        """Append one validated user, assistant, or system-event message."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        cursor = self._connection.execute(
            """
            INSERT INTO review_messages (
                session_id, role, content, structured_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                session_id,
                draft.role,
                draft.content,
                _dump_json(draft.structured_data),
                _to_utc_iso(created_at),
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get(self, message_id: int) -> ReviewMessage | None:
        """Return one persisted review message, or ``None`` when missing."""
        if message_id <= 0:
            raise ValueError("message_id must be positive")
        row = self._connection.execute(
            "SELECT * FROM review_messages WHERE id = ?", (message_id,)
        ).fetchone()
        return _review_message_from_row(row) if row is not None else None

    def list_for_session(self, session_id: int) -> tuple[ReviewMessage, ...]:
        """Return the complete conversation in stable display order."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        rows = self._connection.execute(
            """
            SELECT * FROM review_messages
            WHERE session_id = ?
            ORDER BY created_at, id
            """,
            (session_id,),
        ).fetchall()
        return tuple(_review_message_from_row(row) for row in rows)

    def _require(self, message_id: int) -> ReviewMessage:
        message = self.get(message_id)
        if message is None:
            raise DatabaseError("review message was not found")
        return message


class ReviewErrorRepository:
    """Persist Agent diagnoses while keeping user confirmation explicit."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create_candidate(
        self,
        session_id: int,
        draft: ReviewErrorDraft,
        created_at: datetime,
    ) -> ReviewError:
        """Store a validated diagnosis as inactive candidate memory."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        cursor = self._connection.execute(
            """
            INSERT INTO review_errors (
                session_id, error_type, summary, evidence_json, confidence,
                user_status, created_at
            ) VALUES (?, ?, ?, ?, ?, 'candidate', ?)
            """,
            (
                session_id,
                draft.error_type,
                draft.summary,
                _dump_json(
                    [item.model_dump(mode="json") for item in draft.evidence]
                ),
                draft.confidence,
                _to_utc_iso(created_at),
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get(
        self,
        error_id: int,
        profile_id: int | None = None,
    ) -> ReviewError | None:
        """Return one persisted diagnosis, or ``None`` when missing."""
        if error_id <= 0:
            raise ValueError("error_id must be positive")
        if profile_id is None:
            row = self._connection.execute(
                "SELECT * FROM review_errors WHERE id = ?", (error_id,)
            ).fetchone()
        else:
            row = self._connection.execute(
                """
                SELECT error.*
                FROM review_errors AS error
                JOIN review_sessions AS session ON session.id = error.session_id
                WHERE error.id = ? AND session.profile_id = ?
                """,
                (error_id, profile_id),
            ).fetchone()
        return _review_error_from_row(row) if row is not None else None

    def list_for_session(self, session_id: int) -> tuple[ReviewError, ...]:
        """Return all diagnoses for a session, including inactive candidates."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        rows = self._connection.execute(
            """
            SELECT * FROM review_errors
            WHERE session_id = ?
            ORDER BY created_at, id
            """,
            (session_id,),
        ).fetchall()
        return tuple(_review_error_from_row(row) for row in rows)

    def get_latest_candidate_for_profile(
        self, profile_id: int
    ) -> ReviewError | None:
        """Return the newest diagnosis still waiting for this user's feedback."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        row = self._connection.execute(
            """
            SELECT errors.*
            FROM review_errors AS errors
            JOIN review_sessions AS sessions
              ON sessions.id = errors.session_id
            WHERE sessions.profile_id = ?
              AND errors.user_status = 'candidate'
            ORDER BY errors.created_at DESC, errors.id DESC
            LIMIT 1
            """,
            (profile_id,),
        ).fetchone()
        return _review_error_from_row(row) if row is not None else None

    def list_active_for_profile(self, profile_id: int) -> tuple[ReviewError, ...]:
        """Return only user-confirmed or user-edited active memory rows."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        rows = self._connection.execute(
            """
            SELECT errors.*
            FROM review_errors AS errors
            JOIN review_sessions AS sessions
              ON sessions.id = errors.session_id
            WHERE sessions.profile_id = ?
              AND errors.user_status IN ('confirmed', 'edited')
            ORDER BY errors.confirmed_at DESC, errors.id DESC
            """,
            (profile_id,),
        ).fetchall()
        return tuple(_review_error_from_row(row) for row in rows)

    def list_active_memory_records(
        self, profile_id: int
    ) -> tuple[ReviewMemoryRecord, ...]:
        """Return confirmed/edited errors with only problem identity and tags."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        rows = self._connection.execute(
            """
            SELECT errors.*, sessions.problem_id AS source_problem_id,
                   sessions.problem_ref AS source_problem_ref,
                   problems.tags_json AS source_tags_json
            FROM review_errors AS errors
            JOIN review_sessions AS sessions
              ON sessions.id = errors.session_id
            LEFT JOIN problems ON problems.id = sessions.problem_id
            WHERE sessions.profile_id = ?
              AND errors.user_status IN ('confirmed', 'edited')
            ORDER BY errors.confirmed_at DESC, errors.id DESC
            """,
            (profile_id,),
        ).fetchall()
        try:
            records: list[ReviewMemoryRecord] = []
            for row in rows:
                raw_tags = (
                    json.loads(row["source_tags_json"])
                    if row["source_tags_json"] is not None
                    else []
                )
                if not isinstance(raw_tags, list) or not all(
                    isinstance(tag, str) for tag in raw_tags
                ):
                    raise TypeError("memory tags must be a list of strings")
                records.append(
                    ReviewMemoryRecord(
                        error=_review_error_from_row(row),
                        problem_id=row["source_problem_id"],
                        problem_ref=row["source_problem_ref"],
                        problem_tags=tuple(raw_tags),
                    )
                )
            return tuple(records)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise DatabaseError("active memory data is invalid") from exc

    def update_user_status(
        self,
        error_id: int,
        status: ReviewErrorStatus,
        updated_at: datetime,
        *,
        user_note: str | None = None,
    ) -> ReviewError:
        """Save the user's decision and activate only confirmed or edited errors."""
        if error_id <= 0:
            raise ValueError("error_id must be positive")
        if status not in {"candidate", "confirmed", "rejected", "edited"}:
            raise ValueError("unsupported review error status")
        confirmed_at = (
            _to_utc_iso(updated_at)
            if status in {"confirmed", "edited"}
            else None
        )
        cursor = self._connection.execute(
            """
            UPDATE review_errors
            SET user_status = ?, user_note = ?, confirmed_at = ?
            WHERE id = ?
            """,
            (status, user_note, confirmed_at, error_id),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("review error was not found")
        return self._require(error_id)

    def apply_user_edit(
        self,
        error_id: int,
        edit: ReviewErrorEdit,
        updated_at: datetime,
    ) -> ReviewError:
        """Replace the candidate judgment while its model run keeps the original."""
        if error_id <= 0:
            raise ValueError("error_id must be positive")
        cursor = self._connection.execute(
            """
            UPDATE review_errors
            SET error_type = ?, summary = ?, evidence_json = '[]',
                user_status = 'edited', user_note = ?, confirmed_at = ?
            WHERE id = ? AND user_status = 'candidate'
            """,
            (
                edit.error_type,
                edit.summary,
                "用户修改了模型候选诊断",
                _to_utc_iso(updated_at),
                error_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("review error is not an editable candidate")
        return self._require(error_id)

    def _require(self, error_id: int) -> ReviewError:
        error = self.get(error_id)
        if error is None:
            raise DatabaseError("review error was not found")
        return error


class AgentRunRepository:
    """Persist traceable model-call metadata without storing credentials."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def create(self, draft: AgentRunDraft, created_at: datetime) -> AgentRun:
        """Store one model call and its current deterministic validation result."""
        cursor = self._connection.execute(
            """
            INSERT INTO agent_runs (
                session_id, model, prompt_version, input_summary_json,
                raw_output, parsed_output_json, validation_status,
                validation_errors_json, latency_ms, input_tokens, output_tokens,
                created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                draft.session_id,
                draft.model,
                draft.prompt_version,
                _dump_json(draft.input_summary),
                draft.raw_output,
                _dump_json(draft.parsed_output),
                draft.validation_status,
                _dump_json(draft.validation_errors),
                draft.latency_ms,
                draft.input_tokens,
                draft.output_tokens,
                _to_utc_iso(created_at),
            ),
        )
        return self._require(int(cursor.lastrowid))

    def get(self, run_id: int) -> AgentRun | None:
        """Return one persisted model-call trace, or ``None`` when missing."""
        if run_id <= 0:
            raise ValueError("run_id must be positive")
        row = self._connection.execute(
            "SELECT * FROM agent_runs WHERE id = ?", (run_id,)
        ).fetchone()
        return _agent_run_from_row(row) if row is not None else None

    def list_for_session(self, session_id: int) -> tuple[AgentRun, ...]:
        """Return model calls for one session in execution order."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        rows = self._connection.execute(
            """
            SELECT * FROM agent_runs
            WHERE session_id = ?
            ORDER BY created_at, id
            """,
            (session_id,),
        ).fetchall()
        return tuple(_agent_run_from_row(row) for row in rows)

    def update_validation(
        self,
        run_id: int,
        status: AgentValidationStatus,
        *,
        parsed_output: dict[str, object] | None,
        validation_errors: tuple[str, ...] | None,
    ) -> AgentRun:
        """Replace a run's parsed result after deterministic validation."""
        if run_id <= 0:
            raise ValueError("run_id must be positive")
        if status not in {"passed", "failed", "retried"}:
            raise ValueError("unsupported Agent validation status")
        cursor = self._connection.execute(
            """
            UPDATE agent_runs
            SET validation_status = ?, parsed_output_json = ?,
                validation_errors_json = ?
            WHERE id = ?
            """,
            (
                status,
                _dump_json(parsed_output),
                _dump_json(validation_errors),
                run_id,
            ),
        )
        if cursor.rowcount != 1:
            raise DatabaseError("Agent run was not found")
        return self._require(run_id)

    def _require(self, run_id: int) -> AgentRun:
        run = self.get(run_id)
        if run is None:
            raise DatabaseError("Agent run was not found")
        return run


class SubmissionRepository:
    """Persist stable submission rows and refresh optional authenticated source."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def insert(
        self,
        profile_id: int,
        problem_id: int,
        submission: CodeforcesSubmission,
        synced_at: datetime,
    ) -> bool:
        """Insert metadata or refresh its source, returning whether the row is new."""
        participant_type = (
            submission.author.participant_type if submission.author is not None else None
        )
        existing = self._connection.execute(
            "SELECT profile_id FROM submissions WHERE submission_id = ?",
            (submission.id,),
        ).fetchone()
        if existing is not None and int(existing["profile_id"]) != profile_id:
            raise DatabaseError("submission belongs to a different local profile")
        source_synced_at = (
            _to_utc_iso(synced_at) if submission.source_code is not None else None
        )
        self._connection.execute(
            """
            INSERT INTO submissions (
                submission_id, profile_id, problem_id, verdict, language,
                passed_test_count, time_ms, memory_bytes, participant_type,
                source_code, source_synced_at, submitted_at, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(submission_id) DO UPDATE SET
                source_code = CASE
                    WHEN excluded.source_code IS NOT NULL
                    THEN excluded.source_code
                    ELSE submissions.source_code
                END,
                source_synced_at = CASE
                    WHEN excluded.source_code IS NOT NULL
                    THEN excluded.source_synced_at
                    ELSE submissions.source_synced_at
                END
            """,
            (
                submission.id,
                profile_id,
                problem_id,
                submission.verdict,
                submission.programming_language,
                submission.passed_test_count,
                submission.time_consumed_millis,
                submission.memory_consumed_bytes,
                participant_type,
                submission.source_code,
                source_synced_at,
                _timestamp_to_utc_iso(submission.creation_time_seconds),
                _to_utc_iso(synced_at),
            ),
        )
        return existing is None

    def list_review_sources(
        self,
        profile_id: int,
        *,
        limit: int = 50,
    ) -> tuple[SubmissionReviewSource, ...]:
        """Return recent authenticated sources for the profile's review picker."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = self._connection.execute(
            """
            SELECT s.submission_id, s.problem_id, p.contest_id,
                   p.problem_index, p.name AS problem_name, s.verdict,
                   s.source_code, s.submitted_at
            FROM submissions AS s
            JOIN problems AS p ON p.id = s.problem_id
            WHERE s.profile_id = ? AND s.source_code IS NOT NULL
            ORDER BY s.submitted_at DESC, s.submission_id DESC
            LIMIT ?
            """,
            (profile_id, limit),
        ).fetchall()
        try:
            return tuple(
                SubmissionReviewSource(
                    submission_id=row["submission_id"],
                    problem_id=row["problem_id"],
                    contest_id=row["contest_id"],
                    problem_index=row["problem_index"],
                    problem_name=row["problem_name"],
                    verdict=row["verdict"],
                    source_code=row["source_code"],
                    submitted_at=_require_utc_iso(row["submitted_at"]),
                )
                for row in rows
            )
        except (TypeError, ValueError) as exc:
            raise DatabaseError("submission source data is invalid") from exc


def _review_session_from_row(row: sqlite3.Row) -> ReviewSession:
    try:
        return ReviewSession(
            id=row["id"],
            profile_id=row["profile_id"],
            problem_id=row["problem_id"],
            problem_ref=row["problem_ref"],
            statement_text=row["statement_text"],
            constraints_text=row["constraints_text"],
            source_code=row["source_code"],
            initial_approach=row["initial_approach"],
            verdict=row["verdict"],
            learning_pace=row["learning_pace"],
            thinking_mode=row["thinking_mode"],
            current_stage=row["current_stage"],
            hint_level=row["hint_level"],
            stuck_count=row["stuck_count"],
            status=row["status"],
            created_at=_require_utc_iso(row["created_at"]),
            updated_at=_require_utc_iso(row["updated_at"]),
        )
    except (TypeError, ValueError) as exc:
        raise DatabaseError("review session data is invalid") from exc


def _review_message_from_row(row: sqlite3.Row) -> ReviewMessage:
    try:
        return ReviewMessage(
            id=row["id"],
            session_id=row["session_id"],
            role=row["role"],
            content=row["content"],
            structured_data=_load_optional_json(row["structured_json"]),
            created_at=_require_utc_iso(row["created_at"]),
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise DatabaseError("review message data is invalid") from exc


def _review_error_from_row(row: sqlite3.Row) -> ReviewError:
    try:
        return ReviewError(
            id=row["id"],
            session_id=row["session_id"],
            error_type=row["error_type"],
            summary=row["summary"],
            evidence=_load_required_json(row["evidence_json"]),
            confidence=row["confidence"],
            user_status=row["user_status"],
            user_note=row["user_note"],
            created_at=_require_utc_iso(row["created_at"]),
            confirmed_at=_parse_utc_iso(row["confirmed_at"]),
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise DatabaseError("review error data is invalid") from exc


def _agent_run_from_row(row: sqlite3.Row) -> AgentRun:
    try:
        return AgentRun(
            id=row["id"],
            session_id=row["session_id"],
            model=row["model"],
            prompt_version=row["prompt_version"],
            input_summary=_load_required_json(row["input_summary_json"]),
            raw_output=row["raw_output"],
            parsed_output=_load_optional_json(row["parsed_output_json"]),
            validation_status=row["validation_status"],
            validation_errors=_load_optional_json(row["validation_errors_json"]),
            latency_ms=row["latency_ms"],
            input_tokens=row["input_tokens"],
            output_tokens=row["output_tokens"],
            created_at=_require_utc_iso(row["created_at"]),
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise DatabaseError("Agent run data is invalid") from exc


def _dump_json(value: object | None) -> str | None:
    if value is None:
        return None
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("value must be JSON serializable") from exc


def _load_optional_json(value: object) -> object | None:
    if value is None:
        return None
    return json.loads(str(value))


def _load_required_json(value: object) -> object:
    if value is None:
        raise ValueError("JSON value is required")
    return json.loads(str(value))


def _to_utc_iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must include timezone information")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _timestamp_to_utc_iso(value: int) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def _user_account_from_row(row: sqlite3.Row) -> UserAccount:
    """Validate one persisted login identity."""
    return UserAccount(
        id=row["id"],
        username=row["username"],
        username_normalized=row["username_normalized"],
        status=row["status"],
        failed_login_count=row["failed_login_count"],
        locked_until=_parse_utc_iso(row["locked_until"]),
        cf_verified_at=_require_utc_iso(row["cf_verified_at"]),
        last_login_at=_parse_utc_iso(row["last_login_at"]),
        password_changed_at=_require_utc_iso(row["password_changed_at"]),
        created_at=_require_utc_iso(row["created_at"]),
        updated_at=_require_utc_iso(row["updated_at"]),
    )


def _auth_session_from_row(row: sqlite3.Row) -> AuthSession:
    """Validate one persisted authentication session."""
    return AuthSession(
        id=row["id"],
        user_id=row["user_id"],
        created_at=_require_utc_iso(row["created_at"]),
        last_seen_at=_require_utc_iso(row["last_seen_at"]),
        expires_at=_require_utc_iso(row["expires_at"]),
        idle_expires_at=_require_utc_iso(row["idle_expires_at"]),
        revoked_at=_parse_utc_iso(row["revoked_at"]),
    )


def _require_solved_count(value: object) -> int:
    """Reject incomplete cache rows before they reach recommendation code."""
    if not isinstance(value, int) or value < 0:
        raise ValueError("solved_count must be a non-negative integer")
    return value


def _parse_utc_iso(value: object) -> datetime | None:
    """Parse an optional database UTC timestamp without silently accepting naive time."""
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise DatabaseError("database timestamp is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DatabaseError("database timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def _require_utc_iso(value: object) -> datetime:
    """Parse a required UTC timestamp for a persisted submission."""
    parsed = _parse_utc_iso(value)
    if parsed is None:
        raise ValueError("timestamp is required")
    return parsed
    CredentialStatus,
    CurrentUser,
