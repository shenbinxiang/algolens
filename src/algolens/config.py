"""Load and validate application settings from ``.env`` and the environment."""

from __future__ import annotations

import os
import base64
import binascii
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)


class Settings(BaseModel):
    """Validated runtime settings for AlgoLens."""

    model_config = ConfigDict(validate_default=True)

    deepseek_api_key: SecretStr | None = None
    deepseek_base_url: AnyHttpUrl = "https://api.deepseek.com"
    deepseek_model_fast: str = "deepseek-v4-flash"
    deepseek_model_pro: str = "deepseek-v4-pro"
    deepseek_timeout_fast_seconds: int = Field(default=30, ge=1, le=1_800)
    deepseek_timeout_deep_seconds: int = Field(default=300, ge=1, le=1_800)
    codeforces_api_base_url: AnyHttpUrl = "https://codeforces.com/api"
    codeforces_api_key: SecretStr | None = None
    codeforces_api_secret: SecretStr | None = None
    database_path: Path = Path("data/algolens.db")
    app_env: Literal["development", "test", "production"] = "development"
    auth_master_key: SecretStr | None = None
    auth_key_version: int = Field(default=1, ge=1)
    auth_session_absolute_seconds: int = Field(
        default=604_800, ge=300, le=2_592_000
    )
    auth_session_idle_seconds: int = Field(
        default=86_400, ge=300, le=604_800
    )
    auth_cookie_name: str = Field(
        default="algolens_session", pattern=r"^[A-Za-z0-9_-]{1,64}$"
    )

    @field_validator("deepseek_api_key", mode="before")
    @classmethod
    def empty_key_is_unconfigured(cls, value: Any) -> Any:
        """Treat an empty DeepSeek key as an optional, unconfigured value."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator(
        "codeforces_api_key",
        "codeforces_api_secret",
        mode="before",
    )
    @classmethod
    def empty_codeforces_credential_is_unconfigured(cls, value: Any) -> Any:
        """Treat blank Codeforces credentials as absent anonymous-sync settings."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("auth_master_key", mode="before")
    @classmethod
    def empty_auth_master_key_is_unconfigured(cls, value: Any) -> Any:
        """Treat a blank server master key as disabled multi-user auth."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("auth_master_key")
    @classmethod
    def validate_auth_master_key(
        cls, value: SecretStr | None
    ) -> SecretStr | None:
        """Require an exact 32-byte URL-safe Base64 master key."""
        if value is None:
            return None
        try:
            decoded = base64.urlsafe_b64decode(
                value.get_secret_value().encode("ascii")
            )
        except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
            raise ValueError(
                "AUTH_MASTER_KEY must be URL-safe Base64"
            ) from exc
        if len(decoded) != 32:
            raise ValueError(
                "AUTH_MASTER_KEY must decode to exactly 32 bytes"
            )
        return value

    @model_validator(mode="after")
    def require_complete_codeforces_credentials(self) -> Settings:
        """Reject a partial credential pair instead of silently changing mode."""
        if (self.codeforces_api_key is None) != (
            self.codeforces_api_secret is None
        ):
            raise ValueError(
                "CODEFORCES_API_KEY and CODEFORCES_API_SECRET must be set together"
            )
        return self

    @model_validator(mode="after")
    def require_idle_expiry_within_absolute_expiry(self) -> Settings:
        """Prevent an idle session window longer than absolute lifetime."""
        if (
            self.auth_session_idle_seconds
            > self.auth_session_absolute_seconds
        ):
            raise ValueError(
                "AUTH_SESSION_IDLE_SECONDS must not exceed "
                "AUTH_SESSION_ABSOLUTE_SECONDS"
            )
        return self

    @field_validator("deepseek_model_fast", "deepseek_model_pro", mode="before")
    @classmethod
    def require_non_empty_model_name(cls, value: Any) -> Any:
        """Reject empty model names while normalizing surrounding whitespace."""
        if not isinstance(value, str) or not value.strip():
            raise ValueError("model name must not be empty")
        return value.strip()

    @field_validator("database_path", mode="before")
    @classmethod
    def require_non_empty_database_path(cls, value: Any) -> Any:
        """Reject an empty database path before converting it to ``Path``."""
        if isinstance(value, str) and not value.strip():
            raise ValueError("database path must not be empty")
        return value

    @property
    def deepseek_enabled(self) -> bool:
        """Return whether features that call DeepSeek can be enabled."""
        return self.deepseek_api_key is not None

    @property
    def codeforces_auth_enabled(self) -> bool:
        """Return whether own-submission source synchronization is configured."""
        return (
            self.codeforces_api_key is not None
            and self.codeforces_api_secret is not None
        )

    @property
    def multi_user_enabled(self) -> bool:
        """Return whether the ASGI authentication layer can be enabled."""
        return self.auth_master_key is not None


_ENV_TO_FIELD = {
    "DEEPSEEK_API_KEY": "deepseek_api_key",
    "DEEPSEEK_BASE_URL": "deepseek_base_url",
    "DEEPSEEK_MODEL_FAST": "deepseek_model_fast",
    "DEEPSEEK_MODEL_PRO": "deepseek_model_pro",
    "DEEPSEEK_TIMEOUT_FAST_SECONDS": "deepseek_timeout_fast_seconds",
    "DEEPSEEK_TIMEOUT_DEEP_SECONDS": "deepseek_timeout_deep_seconds",
    "CODEFORCES_API_BASE_URL": "codeforces_api_base_url",
    "CODEFORCES_API_KEY": "codeforces_api_key",
    "CODEFORCES_API_SECRET": "codeforces_api_secret",
    "DATABASE_PATH": "database_path",
    "APP_ENV": "app_env",
    "AUTH_MASTER_KEY": "auth_master_key",
    "AUTH_KEY_VERSION": "auth_key_version",
    "AUTH_SESSION_ABSOLUTE_SECONDS": "auth_session_absolute_seconds",
    "AUTH_SESSION_IDLE_SECONDS": "auth_session_idle_seconds",
    "AUTH_COOKIE_NAME": "auth_cookie_name",
}


def load_settings(
    env_file: str | Path | None = ".env",
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Load settings, giving process environment values precedence over ``.env``."""
    file_values = dotenv_values(env_file) if env_file is not None else {}
    environment = os.environ if environ is None else environ
    values: dict[str, Any] = {}

    for env_name, field_name in _ENV_TO_FIELD.items():
        file_value = file_values.get(env_name)
        if file_value is not None:
            values[field_name] = file_value
        if env_name in environment:
            values[field_name] = environment[env_name]

    return Settings.model_validate(values)
