"""Security and isolation regression tests for the V0.3 multi-user boundary."""

from __future__ import annotations

import base64
import hashlib
import importlib
import sqlite3
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect
from streamlit.testing.v1 import AppTest

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message="Using `httpx` with `starlette.testclient` is deprecated",
    )
    from starlette.testclient import TestClient

from algolens.auth_service import (
    AccountLockedError,
    AuthService,
    CsrfValidationError,
    InvalidCredentialsError,
    RegistrationError,
    SessionInvalidError,
)
from algolens.credential_service import (
    CredentialDecryptionError,
    CredentialService,
)
from algolens.database import (
    AuthSessionRepository,
    DatabaseError,
    ProfileRepository,
    ReviewSessionRepository,
    ReviewErrorRepository,
    UserRepository,
    connect_database,
    initialize_database,
    inspect_unowned_private_records,
)
from algolens.models import (
    CodeforcesSubmission,
    CodeforcesUser,
    ReviewErrorDraft,
    ReviewErrorEvidence,
    ReviewSessionDraft,
)
from algolens.review_service import (
    ReviewSessionNotFoundError,
    ReviewSessionService,
)
from algolens.dashboard_service import DashboardService, DashboardServiceError
from algolens.memory_service import MemoryFeedbackError, MemoryService
from algolens.user_context import (
    current_user_from_headers,
    inject_current_user_headers,
)
from scripts.migrate_multi_user import migrate_and_audit

UTC = timezone.utc
NOW = datetime(2026, 7, 26, 0, 0, tzinfo=UTC)
MASTER_KEY = b"0123456789abcdef0123456789abcdef"


def _submission(handle: str, submission_id: int = 1) -> CodeforcesSubmission:
    return CodeforcesSubmission.model_validate(
        {
            "id": submission_id,
            "creationTimeSeconds": 1_700_000_000,
            "problem": {
                "contestId": 1,
                "index": "A",
                "name": "A",
                "tags": ["math"],
            },
            "author": {
                "participantType": "PRACTICE",
                "members": [{"handle": handle}],
            },
            "verdict": "WRONG_ANSWER",
            "source": "int main() { return 0; }",
        }
    )


class FakeRegistrationClient:
    def __init__(self, canonical_handle: str, *, with_source: bool = True) -> None:
        self.canonical_handle = canonical_handle
        self.with_source = with_source

    def get_user_info(self, handle: str) -> CodeforcesUser:
        return CodeforcesUser(handle=self.canonical_handle, rating=1200)

    def get_user_submissions(
        self, handle: str, *, from_index: int = 1, count: int = 1000
    ) -> list[CodeforcesSubmission]:
        if not self.with_source:
            item = _submission(self.canonical_handle)
            return [item.model_copy(update={"source_code": None})]
        return [_submission(self.canonical_handle)]


def _services(
    database_path: Path,
    *,
    now: datetime = NOW,
) -> tuple[CredentialService, AuthService]:
    credentials = CredentialService(
        database_path,
        master_key=MASTER_KEY,
        key_version=1,
    )
    auth = AuthService(
        database_path,
        credentials,
        source_hmac_key=MASTER_KEY,
        now=lambda: now,
    )
    return credentials, auth


def _register(
    auth: AuthService,
    handle: str,
    *,
    password: str = "correct horse battery staple",
):
    return auth.register(
        requested_handle=handle.lower(),
        password=password,
        cf_api_key=f"cf-key-{handle}",
        cf_api_secret=f"cf-secret-{handle}",
        deepseek_api_key=f"deepseek-{handle}",
        cf_client=FakeRegistrationClient(handle),
        source_fingerprint=auth.fingerprint_source(f"source-{handle}"),
    )


def test_schema_six_enables_wal_and_preserves_unowned_legacy_rows(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "algolens.db"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO profiles (cf_handle, created_at, updated_at)
            VALUES ('legacy', ?, ?)
            """,
            (NOW.isoformat(), NOW.isoformat()),
        )
        connection.commit()
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        counts = inspect_unowned_private_records(connection)
        assert counts["profiles"] == 1
        assert all(count == 0 for table, count in counts.items() if table != "profiles")


def test_wal_allows_two_short_writers_without_lost_rows(tmp_path: Path) -> None:
    database_path = tmp_path / "concurrent.db"
    initialize_database(database_path)

    def insert_attempt(index: int) -> None:
        with connect_database(database_path) as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO auth_attempts (
                        source_fingerprint, action, outcome, created_at
                    ) VALUES (?, 'login', 'invalid', ?)
                    """,
                    (f"source-{index}", NOW.isoformat()),
                )

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(insert_attempt, range(20)))
    with connect_database(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM auth_attempts"
        ).fetchone()[0] == 20
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_audited_migration_creates_recoverable_backup(tmp_path: Path) -> None:
    database_path = tmp_path / "source.db"
    backup_directory = tmp_path / "backups"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        connection.execute(
            """
            INSERT INTO profiles (cf_handle, created_at, updated_at)
            VALUES ('legacy', ?, ?)
            """,
            (NOW.isoformat(), NOW.isoformat()),
        )
        connection.commit()

    report = migrate_and_audit(database_path, backup_directory)

    assert report["after_schema"] == 6
    assert report["integrity_check"] == "ok"
    assert report["business_counts"]["profiles"] == 1
    backup_path = Path(report["backup"])
    assert backup_path.is_file()
    with sqlite3.connect(backup_path) as backup:
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert backup.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 1


def test_credentials_use_distinct_nonces_and_bound_ciphertext(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "algolens.db"
    credentials, auth = _services(database_path)
    first = _register(auth, "Tourist")
    second = _register(auth, "Petr")

    restored = credentials.decrypt_for_user(first.user.id)
    assert restored.cf_api_key == "cf-key-Tourist"
    assert restored.cf_api_secret == "cf-secret-Tourist"
    assert restored.deepseek_api_key == "deepseek-Tourist"
    status = credentials.get_status(first.user.id)
    assert status is not None
    assert status.cf_key_suffix == "rist"

    with connect_database(database_path) as connection:
        row = connection.execute(
            "SELECT * FROM user_credentials WHERE user_id = ?",
            (first.user.id,),
        ).fetchone()
        assert len(
            {
                bytes(row["cf_api_key_nonce"]),
                bytes(row["cf_api_secret_nonce"]),
                bytes(row["deepseek_api_key_nonce"]),
            }
        ) == 3
        other = connection.execute(
            "SELECT cf_api_key_ciphertext, cf_api_key_nonce "
            "FROM user_credentials WHERE user_id = ?",
            (second.user.id,),
        ).fetchone()
        connection.execute(
            """
            UPDATE user_credentials
            SET cf_api_key_ciphertext = ?, cf_api_key_nonce = ?
            WHERE user_id = ?
            """,
            (
                other["cf_api_key_ciphertext"],
                other["cf_api_key_nonce"],
                first.user.id,
            ),
        )
        connection.commit()

    with pytest.raises(CredentialDecryptionError):
        credentials.decrypt_for_user(first.user.id)
    database_bytes = database_path.read_bytes()
    assert b"cf-secret-Tourist" not in database_bytes
    assert b"deepseek-Tourist" not in database_bytes


def test_registration_is_canonical_atomic_and_requires_source(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "algolens.db"
    credentials, auth = _services(database_path)
    result = _register(auth, "Tourist")

    assert result.user.username == "Tourist"
    assert result.user.username_normalized == "tourist"
    assert credentials.get_status(result.user.id) is not None
    with connect_database(database_path) as connection:
        stored = connection.execute(
            "SELECT token_hash FROM auth_sessions WHERE user_id = ?",
            (result.user.id,),
        ).fetchone()
        assert bytes(stored["token_hash"]) == hashlib.sha256(
            result.issued_session.token.encode("ascii")
        ).digest()
        assert result.issued_session.token.encode() not in database_path.read_bytes()

    with pytest.raises(RegistrationError):
        _register(auth, "TOURIST")
    with pytest.raises(RegistrationError):
        auth.register(
            requested_handle="petr",
            password="correct horse battery staple",
            cf_api_key="cf-key-Tourist",
            cf_api_secret="another-secret",
            deepseek_api_key="another-deepseek",
            cf_client=FakeRegistrationClient("Petr"),
            source_fingerprint=auth.fingerprint_source("petr-duplicate-key"),
        )
    with pytest.raises(RegistrationError):
        auth.register(
            requested_handle="newbie",
            password="correct horse battery staple",
            cf_api_key="key",
            cf_api_secret="secret",
            deepseek_api_key="deep",
            cf_client=FakeRegistrationClient("Newbie", with_source=False),
            source_fingerprint=auth.fingerprint_source("newbie"),
        )
    with connect_database(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def test_verified_registration_claims_only_matching_legacy_profile(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "legacy.db"
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        owner_profile_id = connection.execute(
            """
            INSERT INTO profiles (cf_handle, created_at, updated_at)
            VALUES ('Tourist', ?, ?)
            """,
            (NOW.isoformat(), NOW.isoformat()),
        ).lastrowid
        other_profile_id = connection.execute(
            """
            INSERT INTO profiles (cf_handle, created_at, updated_at)
            VALUES ('Other', ?, ?)
            """,
            (NOW.isoformat(), NOW.isoformat()),
        ).lastrowid
        connection.commit()
    _, auth = _services(database_path)
    result = _register(auth, "Tourist")
    assert result.profile_id == owner_profile_id
    with connect_database(database_path) as connection:
        owner = connection.execute(
            "SELECT user_id FROM profiles WHERE id = ?", (owner_profile_id,)
        ).fetchone()
        other = connection.execute(
            "SELECT user_id FROM profiles WHERE id = ?", (other_profile_id,)
        ).fetchone()
        assert owner["user_id"] == result.user.id
        assert other["user_id"] is None


def test_login_lockout_session_expiry_csrf_and_logout(tmp_path: Path) -> None:
    database_path = tmp_path / "algolens.db"
    mutable_now = [NOW]
    credentials = CredentialService(
        database_path, master_key=MASTER_KEY, key_version=1
    )
    auth = AuthService(
        database_path,
        credentials,
        source_hmac_key=MASTER_KEY,
        idle_seconds=300,
        now=lambda: mutable_now[0],
    )
    registered = _register(auth, "Tourist")
    source = auth.fingerprint_source("login-source")

    auth.validate_csrf(
        registered.issued_session.token,
        registered.issued_session.csrf_token,
    )
    auth.verify_current_password(
        registered.user.id, "correct horse battery staple"
    )
    with pytest.raises(InvalidCredentialsError):
        auth.verify_current_password(registered.user.id, "wrong")
    with pytest.raises(CsrfValidationError):
        auth.validate_csrf(registered.issued_session.token, "wrong")
    rotated_csrf = auth.consume_csrf(
        registered.issued_session.token,
        registered.issued_session.csrf_token,
    )
    assert rotated_csrf != registered.issued_session.csrf_token
    with pytest.raises(CsrfValidationError):
        auth.consume_csrf(
            registered.issued_session.token,
            registered.issued_session.csrf_token,
        )
    assert auth.validate_session(
        registered.issued_session.token
    ).username == "Tourist"
    for _ in range(4):
        with pytest.raises(InvalidCredentialsError):
            auth.login(
                username="tourist",
                password="wrong",
                source_fingerprint=source,
            )
    with pytest.raises(AccountLockedError):
        auth.login(
            username="Tourist",
            password="wrong",
            source_fingerprint=source,
        )

    with pytest.raises(SessionInvalidError):
        auth.validate_session(registered.issued_session.token)

    expiring = _register(auth, "Petr")
    mutable_now[0] = NOW + timedelta(minutes=6)
    with pytest.raises(SessionInvalidError):
        auth.validate_session(expiring.issued_session.token)


def test_owner_scoped_review_service_hides_other_user_ids(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "algolens.db"
    _, auth = _services(database_path)
    first = _register(auth, "Tourist")
    second = _register(auth, "Petr")
    draft = ReviewSessionDraft(
        problem_ref="Codeforces 1A",
        statement_text="statement",
        constraints_text="n <= 10",
        source_code="int main() {}",
        initial_approach="approach",
        learning_pace="guided",
        thinking_mode="fast",
    )
    first_service = ReviewSessionService(
        database_path, owner_profile_id=first.profile_id
    )
    second_service = ReviewSessionService(
        database_path, owner_profile_id=second.profile_id
    )
    first_session = first_service.create_session(first.profile_id, draft)
    second_session = second_service.create_session(second.profile_id, draft)

    assert first_service.load_session(first_session.session.id).session.profile_id == first.profile_id
    with pytest.raises(ReviewSessionNotFoundError):
        first_service.load_session(second_session.session.id)
    with pytest.raises(ReviewSessionNotFoundError):
        first_service.record_action(
            second_session.session.id,
            "answer",
            content="tampered id",
        )
    with connect_database(database_path) as connection:
        assert (
            ReviewSessionRepository(connection).get(
                second_session.session.id, first.profile_id
            )
            is None
        )

        problem_id = connection.execute(
            """
            INSERT INTO problems (
                contest_id, problem_index, name, tags_json, updated_at
            ) VALUES (1, 'A', 'A', '[]', ?)
            """,
            (NOW.isoformat(),),
        ).lastrowid
        other_plan_id = connection.execute(
            """
            INSERT INTO daily_plans (
                profile_id, plan_date, problem_id, task_type,
                reason, status, created_at
            ) VALUES (?, '2026-07-26', ?, 'upsolve', 'reason', 'pending', ?)
            """,
            (second.profile_id, problem_id, NOW.isoformat()),
        ).lastrowid
        error = ReviewErrorRepository(connection).create_candidate(
            second_session.session.id,
            ReviewErrorDraft(
                error_type="边界条件",
                summary="summary",
                evidence=(ReviewErrorEvidence(line=1, reason="reason"),),
                confidence=0.9,
            ),
            NOW,
        )
        connection.commit()

    with pytest.raises(DashboardServiceError):
        DashboardService(
            database_path, profile_id=first.profile_id
        ).update_daily_plan_status(other_plan_id, "completed")
    with pytest.raises(MemoryFeedbackError):
        MemoryService(
            database_path, owner_profile_id=first.profile_id
        ).confirm_candidate(error.id)


def test_user_headers_strip_spoofed_values() -> None:
    from algolens.models import CurrentUser

    trusted = CurrentUser(user_id=2, profile_id=3, username="Tourist")
    headers = inject_current_user_headers(
        [
            (b"x-algolens-user-id", b"999"),
            (b"x-algolens-profile-id", b"999"),
            (b"x-algolens-username", b"attacker"),
            (b"host", b"example.test"),
        ],
        trusted,
    )
    mapping = {key.decode(): value.decode() for key, value in headers}
    assert current_user_from_headers(mapping) == trusted
    assert [item for item in headers if item[0] == b"x-algolens-user-id"] == [
        (b"x-algolens-user-id", b"2")
    ]


def test_asgi_guard_login_cookie_and_websocket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "asgi.db"
    encoded_key = base64.urlsafe_b64encode(MASTER_KEY).decode()
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("AUTH_MASTER_KEY", encoded_key)
    monkeypatch.setenv("APP_ENV", "test")
    sys.modules.pop("asgi_app", None)
    module = importlib.import_module("asgi_app")
    _register(module.AUTH, "Tourist")

    async def protected_home(request):
        return PlainTextResponse("ok")

    async def protected_websocket(websocket):
        await websocket.accept()
        await websocket.close()

    test_app = Starlette(
        routes=[
            Route("/", protected_home),
            Route("/auth/login", module.login, methods=["GET", "POST"]),
            WebSocketRoute("/_stcore/stream", protected_websocket),
        ],
        middleware=[Middleware(module.AuthenticationMiddleware)],
    )

    with TestClient(test_app, base_url="https://testserver") as client:
        unauthenticated = client.get("/", follow_redirects=False)
        assert unauthenticated.status_code == 303
        assert unauthenticated.headers["location"] == "/auth/login"

        login_page = client.get("/auth/login")
        assert login_page.status_code == 200
        csrf = client.cookies.get(module.FORM_CSRF_COOKIE)
        assert csrf
        response = client.post(
            "/auth/login",
            data={
                "csrf_token": csrf,
                "username": "tourist",
                "password": "correct horse battery staple",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        set_cookie = response.headers.get_list("set-cookie")
        assert any("HttpOnly" in item and "Secure" in item for item in set_cookie)
        assert client.get("/", follow_redirects=False).status_code == 200
        replay = client.post(
            "/auth/login",
            data={
                "csrf_token": csrf,
                "username": "tourist",
                "password": "correct horse battery staple",
            },
            follow_redirects=False,
        )
        assert replay.status_code == 200
        assert "安全校验" in replay.text

    with TestClient(test_app, base_url="https://testserver") as client:
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/_stcore/stream"):
                pass
        assert exc_info.value.code == 4401


def test_production_database_with_users_rejects_legacy_entrypoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "production.db"
    _, auth = _services(database_path)
    _register(auth, "Tourist")
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_MASTER_KEY", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    monkeypatch.setenv("CODEFORCES_API_KEY", "")
    monkeypatch.setenv("CODEFORCES_API_SECRET", "")

    app = AppTest.from_file("app.py").run()

    assert not app.exception
    assert any("不能使用单用户入口" in item.value for item in app.error)
