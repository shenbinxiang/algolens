"""AEAD protection and lifecycle operations for per-user API credentials."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from algolens.config import Settings
from algolens.database import (
    CredentialRepository,
    DatabaseError,
    EncryptedCredentialRecord,
    connect_database,
    initialize_database,
)
from algolens.models import CredentialStatus, DecryptedUserCredentials


class CredentialServiceError(RuntimeError):
    """Base class for safe credential lifecycle failures."""


class CredentialConfigurationError(CredentialServiceError):
    """Raised when the server master key is unavailable or malformed."""


class CredentialNotConfiguredError(CredentialServiceError):
    """Raised when a user has no complete external API credentials."""


class CredentialDecryptionError(CredentialServiceError):
    """Raised when ciphertext metadata is wrong or has been tampered with."""


class CredentialService:
    """Encrypt, decrypt, rotate, and report per-user API credentials."""

    _FIELDS = ("cf_api_key", "cf_api_secret", "deepseek_api_key")

    def __init__(
        self,
        database_path: str | Path,
        *,
        master_key: bytes,
        key_version: int,
    ) -> None:
        if len(master_key) != 32:
            raise CredentialConfigurationError(
                "服务器认证主密钥必须为 32 字节。"
            )
        if key_version < 1:
            raise CredentialConfigurationError("凭据密钥版本必须为正整数。")
        self._database_path = Path(database_path)
        self._master_key = bytes(master_key)
        self._key_version = key_version
        self._aead = AESGCM(self._master_key)

    @classmethod
    def from_settings(cls, settings: Settings) -> CredentialService:
        """Build the service from validated server-only settings."""
        if settings.auth_master_key is None:
            raise CredentialConfigurationError(
                "服务器未配置 AUTH_MASTER_KEY，认证功能已安全停用。"
            )
        raw_key = base64.urlsafe_b64decode(
            settings.auth_master_key.get_secret_value().encode("ascii")
        )
        return cls(
            settings.database_path,
            master_key=raw_key,
            key_version=settings.auth_key_version,
        )

    def build_encrypted_record(
        self,
        user_id: int,
        *,
        cf_api_key: str,
        cf_api_secret: str,
        deepseek_api_key: str,
    ) -> tuple[EncryptedCredentialRecord, str, str]:
        """Encrypt three fields with independent nonces and bound AAD."""
        if user_id <= 0:
            raise ValueError("user_id must be positive")
        values = {
            "cf_api_key": cf_api_key.strip(),
            "cf_api_secret": cf_api_secret.strip(),
            "deepseek_api_key": deepseek_api_key.strip(),
        }
        if any(not value for value in values.values()):
            raise CredentialServiceError("三项 API 凭据都必须填写。")
        encrypted: dict[str, tuple[bytes, bytes]] = {}
        for field_name, plaintext in values.items():
            nonce = os.urandom(12)
            encrypted[field_name] = (
                self._aead.encrypt(
                    nonce,
                    plaintext.encode("utf-8"),
                    self._aad(user_id, field_name, self._key_version),
                ),
                nonce,
            )
        record = EncryptedCredentialRecord(
            user_id=user_id,
            cf_api_key_ciphertext=encrypted["cf_api_key"][0],
            cf_api_key_nonce=encrypted["cf_api_key"][1],
            cf_api_secret_ciphertext=encrypted["cf_api_secret"][0],
            cf_api_secret_nonce=encrypted["cf_api_secret"][1],
            deepseek_api_key_ciphertext=encrypted["deepseek_api_key"][0],
            deepseek_api_key_nonce=encrypted["deepseek_api_key"][1],
            key_version=self._key_version,
        )
        fingerprint = hmac.new(
            self._master_key,
            b"algolens:cf-key-fingerprint:" + values["cf_api_key"].encode(),
            hashlib.sha256,
        ).hexdigest()
        return record, fingerprint, values["cf_api_key"][-4:]

    def replace(
        self,
        user_id: int,
        *,
        cf_api_key: str,
        cf_api_secret: str,
        deepseek_api_key: str,
        cf_verified_at: datetime,
        deepseek_verified_at: datetime | None = None,
    ) -> None:
        """Replace one user's credentials in a single database transaction."""
        record, fingerprint, suffix = self.build_encrypted_record(
            user_id,
            cf_api_key=cf_api_key,
            cf_api_secret=cf_api_secret,
            deepseek_api_key=deepseek_api_key,
        )
        now = datetime.now(timezone.utc)
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                CredentialRepository(connection).upsert(
                    record,
                    cf_key_fingerprint=fingerprint,
                    cf_key_suffix=suffix,
                    cf_verified_at=cf_verified_at,
                    deepseek_verified_at=deepseek_verified_at,
                    updated_at=now,
                )
        except (DatabaseError, sqlite3.Error) as exc:
            raise CredentialServiceError(
                "保存用户凭据失败，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def decrypt_for_user(self, user_id: int) -> DecryptedUserCredentials:
        """Decrypt credentials only for the immediate external-client scope."""
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            record = CredentialRepository(connection).get_encrypted(user_id)
        finally:
            connection.close()
        if record is None:
            raise CredentialNotConfiguredError(
                "当前账号尚未配置完整的 CF 与 DeepSeek 凭据。"
            )
        if record.key_version != self._key_version:
            raise CredentialDecryptionError(
                "凭据密钥版本不可用，请联系管理员完成密钥轮换恢复。"
            )
        try:
            return DecryptedUserCredentials(
                cf_api_key=self._decrypt_field(
                    record.user_id,
                    "cf_api_key",
                    record.cf_api_key_ciphertext,
                    record.cf_api_key_nonce,
                    record.key_version,
                ),
                cf_api_secret=self._decrypt_field(
                    record.user_id,
                    "cf_api_secret",
                    record.cf_api_secret_ciphertext,
                    record.cf_api_secret_nonce,
                    record.key_version,
                ),
                deepseek_api_key=self._decrypt_field(
                    record.user_id,
                    "deepseek_api_key",
                    record.deepseek_api_key_ciphertext,
                    record.deepseek_api_key_nonce,
                    record.key_version,
                ),
            )
        except (InvalidTag, UnicodeDecodeError) as exc:
            raise CredentialDecryptionError(
                "用户凭据完整性校验失败，已拒绝使用。"
            ) from exc

    def get_status(self, user_id: int) -> CredentialStatus | None:
        """Return only masked credential metadata for the account page."""
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            return CredentialRepository(connection).get_status(user_id)
        finally:
            connection.close()

    def delete(self, user_id: int) -> bool:
        """Delete ciphertext so future external calls fail closed."""
        initialize_database(self._database_path)
        connection = connect_database(self._database_path)
        try:
            with connection:
                return CredentialRepository(connection).delete(user_id)
        finally:
            connection.close()

    def _decrypt_field(
        self,
        user_id: int,
        field_name: str,
        ciphertext: bytes,
        nonce: bytes,
        key_version: int,
    ) -> str:
        plaintext = self._aead.decrypt(
            nonce,
            ciphertext,
            self._aad(user_id, field_name, key_version),
        )
        return plaintext.decode("utf-8")

    @staticmethod
    def _aad(user_id: int, field_name: str, key_version: int) -> bytes:
        return (
            f"algolens:user:{user_id}:field:{field_name}:"
            f"key-version:{key_version}"
        ).encode("ascii")
