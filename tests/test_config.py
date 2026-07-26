"""Tests for environment-backed settings and the startup shell."""

import base64
from pathlib import Path

import pytest
from pydantic import ValidationError
from streamlit.testing.v1 import AppTest

from algolens.config import load_settings


def test_config_defaults_without_env_file_or_key() -> None:
    """Defaults are valid and DeepSeek remains disabled when no key is set."""
    settings = load_settings(env_file=None, environ={})

    assert settings.deepseek_enabled is False
    assert str(settings.deepseek_base_url).rstrip("/") == "https://api.deepseek.com"
    assert settings.deepseek_model_fast == "deepseek-v4-flash"
    assert settings.deepseek_model_pro == "deepseek-v4-pro"
    assert settings.deepseek_timeout_fast_seconds == 30
    assert settings.deepseek_timeout_deep_seconds == 300
    assert settings.codeforces_api_key is None
    assert settings.codeforces_api_secret is None
    assert settings.codeforces_auth_enabled is False
    assert settings.database_path == Path("data/algolens.db")
    assert settings.app_env == "development"
    assert settings.multi_user_enabled is False


def test_environment_overrides_dotenv_values(tmp_path: Path) -> None:
    """Process environment values take precedence over values in ``.env``."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "DEEPSEEK_API_KEY=file-secret\n"
        "DEEPSEEK_MODEL_FAST=file-model\n"
        "DATABASE_PATH=data/from-file.db\n",
        encoding="utf-8",
    )

    settings = load_settings(
        env_file=env_file,
        environ={
            "DEEPSEEK_API_KEY": "environment-secret",
            "DEEPSEEK_MODEL_FAST": "environment-model",
            "DEEPSEEK_TIMEOUT_FAST_SECONDS": "45",
            "DEEPSEEK_TIMEOUT_DEEP_SECONDS": "420",
            "APP_ENV": "test",
        },
    )

    assert settings.deepseek_enabled is True
    assert settings.deepseek_api_key is not None
    assert settings.deepseek_api_key.get_secret_value() == "environment-secret"
    assert settings.deepseek_model_fast == "environment-model"
    assert settings.deepseek_timeout_fast_seconds == 45
    assert settings.deepseek_timeout_deep_seconds == 420
    assert settings.database_path == Path("data/from-file.db")
    assert settings.app_env == "test"
    assert "environment-secret" not in repr(settings)


def test_empty_key_is_allowed() -> None:
    """An explicitly empty API key keeps non-Agent features available."""
    settings = load_settings(env_file=None, environ={"DEEPSEEK_API_KEY": "  "})

    assert settings.deepseek_api_key is None
    assert settings.deepseek_enabled is False


def test_codeforces_credentials_load_as_a_redacted_pair() -> None:
    """CF credentials are optional, paired, and hidden from representations."""
    settings = load_settings(
        env_file=None,
        environ={
            "CODEFORCES_API_KEY": "fake-cf-key",
            "CODEFORCES_API_SECRET": "fake-cf-secret",
        },
    )

    assert settings.codeforces_auth_enabled is True
    assert settings.codeforces_api_key is not None
    assert settings.codeforces_api_secret is not None
    assert settings.codeforces_api_key.get_secret_value() == "fake-cf-key"
    assert settings.codeforces_api_secret.get_secret_value() == "fake-cf-secret"
    assert "fake-cf-key" not in repr(settings)
    assert "fake-cf-secret" not in repr(settings)


@pytest.mark.parametrize(
    "environ",
    [
        {"CODEFORCES_API_KEY": "fake-cf-key"},
        {"CODEFORCES_API_SECRET": "fake-cf-secret"},
    ],
)
def test_codeforces_credentials_must_be_configured_together(
    environ: dict[str, str],
) -> None:
    """A partial credential pair cannot silently become anonymous sync."""
    with pytest.raises(ValidationError):
        load_settings(env_file=None, environ=environ)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DEEPSEEK_BASE_URL", "not-a-url"),
        ("DEEPSEEK_MODEL_FAST", ""),
        ("DEEPSEEK_TIMEOUT_FAST_SECONDS", "0"),
        ("DEEPSEEK_TIMEOUT_DEEP_SECONDS", "-1"),
        ("DATABASE_PATH", ""),
        ("APP_ENV", "staging"),
        ("AUTH_MASTER_KEY", "not-a-valid-32-byte-key"),
    ],
)
def test_invalid_required_setting_is_rejected(name: str, value: str) -> None:
    """Invalid required runtime settings fail during Pydantic validation."""
    with pytest.raises(ValidationError):
        load_settings(env_file=None, environ={name: value})


def test_app_starts_without_deepseek_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The Streamlit shell starts and explains that only review needs a key."""
    for name in (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "DEEPSEEK_MODEL_FAST",
        "DEEPSEEK_MODEL_PRO",
        "DEEPSEEK_TIMEOUT_FAST_SECONDS",
        "DEEPSEEK_TIMEOUT_DEEP_SECONDS",
        "CODEFORCES_API_BASE_URL",
        "CODEFORCES_API_KEY",
        "CODEFORCES_API_SECRET",
        "DATABASE_PATH",
        "APP_ENV",
        "AUTH_MASTER_KEY",
        "AUTH_KEY_VERSION",
        "AUTH_SESSION_ABSOLUTE_SECONDS",
        "AUTH_SESSION_IDLE_SECONDS",
        "AUTH_COOKIE_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    # An explicit empty environment value must override any local .env key.
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    database_path = tmp_path / "app.db"
    monkeypatch.setenv("DATABASE_PATH", str(database_path))

    app = AppTest.from_file("app.py").run()

    assert not app.exception
    assert database_path.is_file()

    review = app.switch_page("app_pages/review.py").run()

    assert not review.exception
    assert any("未配置 DeepSeek API Key" in item.value for item in review.warning)


def test_app_does_not_display_key_when_config_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configuration error shown in the UI never includes the API key."""
    secret = "test-secret-must-not-appear"
    monkeypatch.setenv("DEEPSEEK_API_KEY", secret)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "not-a-url")

    app = AppTest.from_file("app.py").run()

    assert not app.exception
    assert len(app.error) == 1
    assert secret not in app.error[0].value


def test_multi_user_master_key_is_validated_and_redacted() -> None:
    """The ASGI auth layer accepts only a 32-byte URL-safe Base64 key."""
    encoded = base64.urlsafe_b64encode(b"x" * 32).decode()
    settings = load_settings(
        env_file=None,
        environ={"AUTH_MASTER_KEY": encoded},
    )

    assert settings.multi_user_enabled is True
    assert settings.auth_master_key is not None
    assert settings.auth_master_key.get_secret_value() == encoded
    assert encoded not in repr(settings)
