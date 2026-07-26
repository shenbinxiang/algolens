"""Registration, Argon2id passwords, rate limits, and session lifecycle."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from algolens.database import (
    AuthAttemptRepository,
    AuthSessionRepository,
    CredentialRepository,
    DatabaseError,
    ProfileRepository,
    UserRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    CodeforcesSubmission,
    CodeforcesUser,
    CurrentUser,
    IssuedAuthSession,
    RegistrationResult,
    UserAccount,
)
from algolens.credential_service import CredentialService


class RegistrationCodeforcesClient(Protocol):
    """Codeforces calls required to prove account ownership."""

    def get_user_info(self, handle: str) -> CodeforcesUser:
        """Return the canonical Codeforces Handle."""
        ...

    def get_user_submissions(
        self, handle: str, *, from_index: int = 1, count: int = 1000
    ) -> list[CodeforcesSubmission]:
        """Return authenticated submissions including available own source."""
        ...


class AuthServiceError(RuntimeError):
    """Base class for user-safe authentication failures."""


class InvalidCredentialsError(AuthServiceError):
    """Raised for a generic username/password authentication failure."""


class AccountLockedError(AuthServiceError):
    """Raised while an account or source is temporarily rate limited."""


class RegistrationError(AuthServiceError):
    """Raised when CF ownership cannot be established atomically."""


class SessionInvalidError(AuthServiceError):
    """Raised when a login session is absent, expired, or revoked."""


class CsrfValidationError(AuthServiceError):
    """Raised when a state-changing request has no valid CSRF token."""


class AuthService:
    """Coordinate authentication without persisting raw secrets or tokens."""

    def __init__(
        self,
        database_path: str | Path,
        credential_service: CredentialService,
        *,
        source_hmac_key: bytes,
        absolute_seconds: int = 604_800,
        idle_seconds: int = 86_400,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        if len(source_hmac_key) < 32:
            raise ValueError("source_hmac_key must contain at least 32 bytes")
        if absolute_seconds < 300 or idle_seconds < 300:
            raise ValueError("session lifetimes must be at least 300 seconds")
        if idle_seconds > absolute_seconds:
            raise ValueError("idle session lifetime cannot exceed absolute lifetime")
        self._database_path = Path(database_path)
        self._credentials = credential_service
        self._source_hmac_key = bytes(source_hmac_key)
        self._absolute_seconds = absolute_seconds
        self._idle_seconds = idle_seconds
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._passwords = PasswordHasher(
            time_cost=3,
            memory_cost=65_536,
            parallelism=4,
            hash_len=32,
            salt_len=16,
        )
        self._dummy_password_hash = self._passwords.hash(
            "algolens-dummy-password-verifier"
        )

    def fingerprint_source(self, source: str) -> str:
        """Return a server-only HMAC digest instead of storing a raw IP."""
        clean_source = source.strip() or "unknown"
        return hmac.new(
            self._source_hmac_key,
            b"algolens:auth-source:" + clean_source.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def register(
        self,
        *,
        requested_handle: str,
        password: str,
        cf_api_key: str,
        cf_api_secret: str,
        deepseek_api_key: str,
        cf_client: RegistrationCodeforcesClient,
        source_fingerprint: str,
    ) -> RegistrationResult:
        """Verify canonical CF ownership and atomically create the account."""
        self._validate_password(password)
        now = self._get_now()
        self._enforce_source_limit(source_fingerprint, "register", now)
        canonical_user = cf_client.get_user_info(requested_handle.strip())
        submissions = cf_client.get_user_submissions(
            canonical_user.handle, count=100
        )
        if not any(item.source_code is not None for item in submissions):
            self._record_attempt(
                canonical_user.handle.casefold(),
                source_fingerprint,
                "register",
                "invalid",
                now,
            )
            raise RegistrationError(
                "无法通过本人源码证明该 Codeforces 账号归属；"
                "当前阶段暂不支持没有可验证提交的账号注册。"
            )

        password_hash = self._passwords.hash(password)
        token, token_hash = self._new_token()
        csrf_token, csrf_hash = self._new_token()
        expires_at = now + timedelta(seconds=self._absolute_seconds)
        idle_expires_at = now + timedelta(seconds=self._idle_seconds)
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                users = UserRepository(connection)
                if users.get_by_username(canonical_user.handle) is not None:
                    raise RegistrationError("该 Codeforces Handle 已注册。")
                user = users.create(
                    username=canonical_user.handle,
                    password_hash=password_hash,
                    cf_verified_at=now,
                    created_at=now,
                )
                profile_id = ProfileRepository(connection).create_for_user(
                    user.id, canonical_user, now
                )
                encrypted, fingerprint, suffix = (
                    self._credentials.build_encrypted_record(
                        user.id,
                        cf_api_key=cf_api_key,
                        cf_api_secret=cf_api_secret,
                        deepseek_api_key=deepseek_api_key,
                    )
                )
                CredentialRepository(connection).upsert(
                    encrypted,
                    cf_key_fingerprint=fingerprint,
                    cf_key_suffix=suffix,
                    cf_verified_at=now,
                    deepseek_verified_at=None,
                    updated_at=now,
                )
                session = AuthSessionRepository(connection).create(
                    user_id=user.id,
                    token_hash=token_hash,
                    csrf_token_hash=csrf_hash,
                    created_at=now,
                    expires_at=expires_at,
                    idle_expires_at=idle_expires_at,
                )
                AuthAttemptRepository(connection).create(
                    username_normalized=user.username_normalized,
                    source_fingerprint=source_fingerprint,
                    action="register",
                    outcome="success",
                    created_at=now,
                )
        except RegistrationError:
            raise
        except (DatabaseError, sqlite3.IntegrityError) as exc:
            raise RegistrationError(
                "账号、Handle 或 CF API Key 已被注册，本次未保存任何凭据。"
            ) from exc
        finally:
            connection.close()
        return RegistrationResult(
            user=user,
            profile_id=profile_id,
            issued_session=IssuedAuthSession(
                session=session,
                token=token,
                csrf_token=csrf_token,
            ),
        )

    def login(
        self,
        *,
        username: str,
        password: str,
        source_fingerprint: str,
    ) -> IssuedAuthSession:
        """Verify a password, apply lockouts, and issue a fresh session."""
        now = self._get_now()
        self._enforce_source_limit(source_fingerprint, "login", now)
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        normalized = username.strip().casefold()
        try:
            with connection:
                users = UserRepository(connection)
                record = users.get_password_record(username)
                if record is None:
                    AuthAttemptRepository(connection).create(
                        username_normalized=normalized or None,
                        source_fingerprint=source_fingerprint,
                        action="login",
                        outcome="invalid",
                        created_at=now,
                    )
                    self._dummy_password_verify(password)
                    connection.commit()
                    raise InvalidCredentialsError("用户名或密码不正确。")
                user = record.user
                if user.status == "disabled":
                    raise InvalidCredentialsError("用户名或密码不正确。")
                if (
                    user.locked_until is not None
                    and user.locked_until > now
                ):
                    AuthAttemptRepository(connection).create(
                        username_normalized=user.username_normalized,
                        source_fingerprint=source_fingerprint,
                        action="login",
                        outcome="locked",
                        created_at=now,
                    )
                    connection.commit()
                    raise AccountLockedError("登录失败次数过多，请稍后再试。")
                try:
                    verified = self._passwords.verify(
                        record.password_hash, password
                    )
                except (VerifyMismatchError, VerificationError, InvalidHashError):
                    verified = False
                if not verified:
                    failed_count = user.failed_login_count + 1
                    locked_until = (
                        now + timedelta(minutes=15)
                        if failed_count >= 5
                        else None
                    )
                    users.record_failed_login(
                        user.id,
                        failed_login_count=failed_count,
                        locked_until=locked_until,
                        updated_at=now,
                    )
                    AuthAttemptRepository(connection).create(
                        username_normalized=user.username_normalized,
                        source_fingerprint=source_fingerprint,
                        action="login",
                        outcome="locked" if locked_until else "invalid",
                        created_at=now,
                    )
                    connection.commit()
                    raise (
                        AccountLockedError("登录失败次数过多，请稍后再试。")
                        if locked_until
                        else InvalidCredentialsError("用户名或密码不正确。")
                    )
                if self._passwords.check_needs_rehash(record.password_hash):
                    users.upgrade_password_hash(
                        user.id,
                        self._passwords.hash(password),
                        now,
                    )
                users.record_login_success(user.id, now)
                issued = self._issue_session(connection, user, now)
                AuthAttemptRepository(connection).create(
                    username_normalized=user.username_normalized,
                    source_fingerprint=source_fingerprint,
                    action="login",
                    outcome="success",
                    created_at=now,
                )
                return issued
        finally:
            connection.close()

    def recover_password(
        self,
        *,
        requested_handle: str,
        new_password: str,
        cf_api_key: str,
        cf_api_secret: str,
        deepseek_api_key: str,
        cf_client: RegistrationCodeforcesClient,
        source_fingerprint: str,
    ) -> IssuedAuthSession:
        """Reset a password only after repeating the same CF ownership proof."""
        self._validate_password(new_password)
        now = self._get_now()
        self._enforce_source_limit(source_fingerprint, "recover", now)
        canonical_user = cf_client.get_user_info(requested_handle.strip())
        submissions = cf_client.get_user_submissions(
            canonical_user.handle, count=100
        )
        if not any(item.source_code is not None for item in submissions):
            raise RegistrationError(
                "无法通过本人源码证明该 Codeforces 账号归属。"
            )
        password_hash = self._passwords.hash(new_password)
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                users = UserRepository(connection)
                existing = users.get_by_username(canonical_user.handle)
                if existing is None:
                    raise RegistrationError("账号恢复验证失败。")
                users.update_password(existing.id, password_hash, now)
                encrypted, fingerprint, suffix = (
                    self._credentials.build_encrypted_record(
                        existing.id,
                        cf_api_key=cf_api_key,
                        cf_api_secret=cf_api_secret,
                        deepseek_api_key=deepseek_api_key,
                    )
                )
                CredentialRepository(connection).upsert(
                    encrypted,
                    cf_key_fingerprint=fingerprint,
                    cf_key_suffix=suffix,
                    cf_verified_at=now,
                    deepseek_verified_at=None,
                    updated_at=now,
                )
                AuthSessionRepository(connection).revoke_all_for_user(
                    existing.id, now
                )
                issued = self._issue_session(connection, existing, now)
                AuthAttemptRepository(connection).create(
                    username_normalized=existing.username_normalized,
                    source_fingerprint=source_fingerprint,
                    action="recover",
                    outcome="success",
                    created_at=now,
                )
                return issued
        except RegistrationError:
            raise
        except (DatabaseError, sqlite3.IntegrityError) as exc:
            raise RegistrationError(
                "账号恢复失败，本次未更改密码或凭据。"
            ) from exc
        finally:
            connection.close()

    def validate_session(self, token: str, *, touch: bool = True) -> CurrentUser:
        """Validate token digest, expiry, revocation, and current user status."""
        now = self._get_now()
        token_hash = self._hash_token(token)
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                repository = AuthSessionRepository(connection)
                record = repository.get_validated(token_hash)
                if record is None:
                    raise SessionInvalidError("登录会话无效，请重新登录。")
                session = record.session
                if (
                    session.revoked_at is not None
                    or session.expires_at <= now
                    or session.idle_expires_at <= now
                ):
                    repository.revoke_by_hash(token_hash, now)
                    raise SessionInvalidError("登录会话已过期，请重新登录。")
                if touch:
                    repository.touch(
                        session.id,
                        last_seen_at=now,
                        idle_expires_at=min(
                            session.expires_at,
                            now + timedelta(seconds=self._idle_seconds),
                        ),
                    )
                return record.current_user
        finally:
            connection.close()

    def validate_csrf(self, token: str, csrf_token: str) -> None:
        """Require the CSRF token bound to the current login session."""
        connection = connect_database(self._database_path)
        try:
            record = AuthSessionRepository(connection).get_validated(
                self._hash_token(token)
            )
        finally:
            connection.close()
        if record is None or not hmac.compare_digest(
            record.csrf_token_hash,
            self._hash_token(csrf_token),
        ):
            raise CsrfValidationError("安全校验已失效，请刷新页面后重试。")

    def consume_csrf(self, token: str, csrf_token: str) -> str:
        """Validate and rotate a CSRF token, rejecting subsequent replay."""
        token_hash = self._hash_token(token)
        connection = connect_database(self._database_path)
        try:
            with connection:
                repository = AuthSessionRepository(connection)
                record = repository.get_validated(token_hash)
                if record is None or not hmac.compare_digest(
                    record.csrf_token_hash,
                    self._hash_token(csrf_token),
                ):
                    raise CsrfValidationError(
                        "安全校验已失效，请刷新页面后重试。"
                    )
                new_token, new_hash = self._new_token()
                repository.rotate_csrf(record.session.id, new_hash)
                return new_token
        finally:
            connection.close()

    def verify_current_password(self, user_id: int, password: str) -> None:
        """Require the current password before changing stored API secrets."""
        connection = connect_database(self._database_path)
        try:
            record = UserRepository(connection).get_password_record_by_id(
                user_id
            )
        finally:
            connection.close()
        if record is None or record.user.status != "active":
            raise InvalidCredentialsError("当前密码不正确。")
        try:
            valid = self._passwords.verify(record.password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            valid = False
        if not valid:
            raise InvalidCredentialsError("当前密码不正确。")

    def logout(self, token: str) -> None:
        """Revoke the presented session token immediately."""
        now = self._get_now()
        connection = connect_database(self._database_path)
        try:
            with connection:
                AuthSessionRepository(connection).revoke_by_hash(
                    self._hash_token(token), now
                )
        finally:
            connection.close()

    def _issue_session(
        self,
        connection: sqlite3.Connection,
        user: UserAccount,
        now: datetime,
    ) -> IssuedAuthSession:
        token, token_hash = self._new_token()
        csrf_token, csrf_hash = self._new_token()
        session = AuthSessionRepository(connection).create(
            user_id=user.id,
            token_hash=token_hash,
            csrf_token_hash=csrf_hash,
            created_at=now,
            expires_at=now + timedelta(seconds=self._absolute_seconds),
            idle_expires_at=now + timedelta(seconds=self._idle_seconds),
        )
        return IssuedAuthSession(
            session=session,
            token=token,
            csrf_token=csrf_token,
        )

    def _enforce_source_limit(
        self,
        source_fingerprint: str,
        action: str,
        now: datetime,
    ) -> None:
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            attempts = AuthAttemptRepository(connection).count_since(
                source_fingerprint=source_fingerprint,
                action=action,  # type: ignore[arg-type]
                since=now - timedelta(minutes=15),
            )
            if attempts >= 10:
                with connection:
                    AuthAttemptRepository(connection).create(
                        username_normalized=None,
                        source_fingerprint=source_fingerprint,
                        action=action,  # type: ignore[arg-type]
                        outcome="rate_limited",
                        created_at=now,
                    )
                raise AccountLockedError("请求过于频繁，请稍后再试。")
        finally:
            connection.close()

    def _record_attempt(
        self,
        username_normalized: str | None,
        source_fingerprint: str,
        action: str,
        outcome: str,
        now: datetime,
    ) -> None:
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                AuthAttemptRepository(connection).create(
                    username_normalized=username_normalized,
                    source_fingerprint=source_fingerprint,
                    action=action,  # type: ignore[arg-type]
                    outcome=outcome,  # type: ignore[arg-type]
                    created_at=now,
                )
        finally:
            connection.close()

    def _dummy_password_verify(self, password: str) -> None:
        try:
            self._passwords.verify(self._dummy_password_hash, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            pass

    @staticmethod
    def _validate_password(password: str) -> None:
        if len(password) < 10 or len(password) > 256:
            raise RegistrationError("网站密码长度必须为 10～256 个字符。")

    @staticmethod
    def _new_token() -> tuple[str, bytes]:
        token = secrets.token_urlsafe(32)
        return token, hashlib.sha256(token.encode("ascii")).digest()

    @staticmethod
    def _hash_token(token: str) -> bytes:
        return hashlib.sha256(token.encode("utf-8")).digest()

    def _get_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("auth clock must return a timezone-aware datetime")
        return now.astimezone(timezone.utc)
