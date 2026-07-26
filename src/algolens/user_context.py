"""Read the authenticated owner injected by the trusted ASGI middleware."""

from __future__ import annotations

from collections.abc import Mapping

from algolens.models import CurrentUser

USER_ID_HEADER = "x-algolens-user-id"
PROFILE_ID_HEADER = "x-algolens-profile-id"
USERNAME_HEADER = "x-algolens-username"
_TRUSTED_HEADERS = {USER_ID_HEADER, PROFILE_ID_HEADER, USERNAME_HEADER}


class UserContextError(RuntimeError):
    """Raised when a Streamlit page lacks a verified owner context."""


def strip_untrusted_user_headers(
    headers: list[tuple[bytes, bytes]],
) -> list[tuple[bytes, bytes]]:
    """Remove user-controlled copies before middleware injects trusted values."""
    return [
        (name, value)
        for name, value in headers
        if name.decode("latin-1").lower() not in _TRUSTED_HEADERS
    ]


def inject_current_user_headers(
    headers: list[tuple[bytes, bytes]],
    current_user: CurrentUser,
) -> list[tuple[bytes, bytes]]:
    """Append the verified owner context to an ASGI HTTP or WebSocket scope."""
    clean = strip_untrusted_user_headers(headers)
    clean.extend(
        (
            (USER_ID_HEADER.encode(), str(current_user.user_id).encode()),
            (PROFILE_ID_HEADER.encode(), str(current_user.profile_id).encode()),
            (USERNAME_HEADER.encode(), current_user.username.encode("utf-8")),
        )
    )
    return clean


def current_user_from_headers(headers: Mapping[str, str]) -> CurrentUser:
    """Validate the middleware-owned headers exposed through ``st.context``."""
    try:
        user_id = int(headers[USER_ID_HEADER])
        profile_id = int(headers[PROFILE_ID_HEADER])
        username = headers[USERNAME_HEADER]
    except (KeyError, TypeError, ValueError) as exc:
        raise UserContextError("当前页面没有有效登录上下文。") from exc
    try:
        return CurrentUser(
            user_id=user_id,
            profile_id=profile_id,
            username=username,
        )
    except ValueError as exc:
        raise UserContextError("当前登录上下文无效。") from exc
