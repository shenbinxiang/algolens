"""Authenticated ASGI entry point for the V0.3 Streamlit application."""

from __future__ import annotations

import base64
import html
import secrets
import sys
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs

import streamlit as st
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from algolens.auth_service import (  # noqa: E402
    AccountLockedError,
    AuthService,
    AuthServiceError,
    CsrfValidationError,
    InvalidCredentialsError,
    RegistrationError,
    SessionInvalidError,
)
from algolens.cf_client import (  # noqa: E402
    GLOBAL_CODEFORCES_RATE_LIMITER,
    CodeforcesClient,
    CodeforcesClientError,
)
from algolens.config import Settings, load_settings  # noqa: E402
from algolens.credential_service import (  # noqa: E402
    CredentialService,
    CredentialServiceError,
)
from algolens.user_context import inject_current_user_headers  # noqa: E402


def _services() -> tuple[Settings, CredentialService, AuthService]:
    settings = load_settings()
    credentials = CredentialService.from_settings(settings)
    master_key = base64.urlsafe_b64decode(
        settings.auth_master_key.get_secret_value().encode("ascii")  # type: ignore[union-attr]
    )
    auth = AuthService(
        settings.database_path,
        credentials,
        source_hmac_key=master_key,
        absolute_seconds=settings.auth_session_absolute_seconds,
        idle_seconds=settings.auth_session_idle_seconds,
    )
    return settings, credentials, auth


SETTINGS, CREDENTIALS, AUTH = _services()
SESSION_COOKIE = SETTINGS.auth_cookie_name
CSRF_COOKIE = f"{SESSION_COOKIE}_csrf"
FORM_CSRF_COOKIE = f"{SESSION_COOKIE}_form_csrf"


def _source(request: Request) -> str:
    if request.client is None:
        return "unknown"
    host = request.client.host
    forwarded = request.headers.get("x-forwarded-for")
    if host in {"127.0.0.1", "::1"} and forwarded:
        return forwarded.split(",", 1)[0].strip()
    return host


async def _form_data(request: Request) -> dict[str, str]:
    content_length = int(request.headers.get("content-length", "0") or "0")
    if content_length > 64_000:
        raise AuthServiceError("表单内容过大。")
    body = await request.body()
    if len(body) > 64_000:
        raise AuthServiceError("表单内容过大。")
    parsed = parse_qs(
        body.decode("utf-8"),
        keep_blank_values=True,
        max_num_fields=20,
    )
    return {key: values[-1] for key, values in parsed.items()}


def _page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(
        "<!doctype html><html lang='zh-CN'><head>"
        "<meta charset='utf-8'><meta name='viewport' "
        "content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)} · AlgoLens</title></head>"
        f"<body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"
    )


def _input(name: str, label: str, *, password: bool = False) -> str:
    input_type = "password" if password else "text"
    autocomplete = "new-password" if password else "off"
    return (
        f"<p><label>{html.escape(label)}<br>"
        f"<input name='{name}' type='{input_type}' "
        f"autocomplete='{autocomplete}' required></label></p>"
    )


def _auth_form(
    *,
    title: str,
    action: str,
    fields: str,
    submit_label: str,
    csrf_token: str,
    message: str | None = None,
) -> HTMLResponse:
    notice = (
        f"<p role='alert'>{html.escape(message)}</p>" if message else ""
    )
    response = _page(
        title,
        notice
        + f"<form method='post' action='{action}'>"
        + f"<input type='hidden' name='csrf_token' value='{csrf_token}'>"
        + fields
        + f"<p><button type='submit'>{html.escape(submit_label)}</button></p>"
        + "</form><p><a href='/auth/login'>登录</a> · "
        + "<a href='/auth/register'>注册</a> · "
        + "<a href='/auth/recover'>找回密码</a></p>",
    )
    response.set_cookie(
        FORM_CSRF_COOKIE,
        csrf_token,
        secure=True,
        httponly=True,
        samesite="lax",
        max_age=600,
    )
    return response


def _validate_form_csrf(request: Request, form: dict[str, str]) -> None:
    cookie_token = request.cookies.get(FORM_CSRF_COOKIE, "")
    form_token = form.get("csrf_token", "")
    if (
        not cookie_token
        or not form_token
        or not secrets.compare_digest(cookie_token, form_token)
    ):
        raise CsrfValidationError("安全校验已失效，请刷新页面后重试。")


def _set_login_cookies(
    response: Response,
    token: str,
    csrf_token: str,
) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        secure=True,
        httponly=True,
        samesite="lax",
        max_age=SETTINGS.auth_session_absolute_seconds,
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        secure=True,
        httponly=False,
        samesite="lax",
        max_age=SETTINGS.auth_session_absolute_seconds,
    )
    response.delete_cookie(FORM_CSRF_COOKIE)


def _set_csrf_cookie(response: Response, csrf_token: str) -> None:
    response.set_cookie(
        CSRF_COOKIE,
        csrf_token,
        secure=True,
        httponly=False,
        samesite="lax",
        max_age=SETTINGS.auth_session_absolute_seconds,
    )


async def login(request: Request) -> Response:
    fields = _input("username", "Codeforces Handle") + _input(
        "password", "AlgoLens 密码", password=True
    )
    if request.method == "GET":
        return _auth_form(
            title="登录",
            action="/auth/login",
            fields=fields,
            submit_label="登录",
            csrf_token=secrets.token_urlsafe(24),
        )
    try:
        form = await _form_data(request)
        _validate_form_csrf(request, form)
        issued = await run_in_threadpool(
            lambda: AUTH.login(
                username=form.get("username", ""),
                password=form.get("password", ""),
                source_fingerprint=AUTH.fingerprint_source(_source(request)),
            )
        )
    except (InvalidCredentialsError, AccountLockedError, CsrfValidationError) as exc:
        return _auth_form(
            title="登录",
            action="/auth/login",
            fields=fields,
            submit_label="登录",
            csrf_token=secrets.token_urlsafe(24),
            message=str(exc),
        )
    response = RedirectResponse("/", status_code=303)
    _set_login_cookies(
        response, issued.token, issued.csrf_token
    )
    return response


def _registration_fields(password_label: str = "AlgoLens 密码") -> str:
    return (
        _input("handle", "Codeforces Handle")
        + _input("password", password_label, password=True)
        + _input("cf_api_key", "Codeforces API Key", password=True)
        + _input("cf_api_secret", "Codeforces API Secret", password=True)
        + _input("deepseek_api_key", "DeepSeek API Key", password=True)
    )


async def register(request: Request) -> Response:
    fields = _registration_fields()
    if request.method == "GET":
        return _auth_form(
            title="注册",
            action="/auth/register",
            fields=fields,
            submit_label="验证并注册",
            csrf_token=secrets.token_urlsafe(24),
        )
    try:
        form = await _form_data(request)
        _validate_form_csrf(request, form)

        def perform_registration():
            with CodeforcesClient(
                str(SETTINGS.codeforces_api_base_url),
                api_key=form.get("cf_api_key"),
                api_secret=form.get("cf_api_secret"),
                rate_limiter=GLOBAL_CODEFORCES_RATE_LIMITER,
            ) as client:
                return AUTH.register(
                    requested_handle=form.get("handle", ""),
                    password=form.get("password", ""),
                    cf_api_key=form.get("cf_api_key", ""),
                    cf_api_secret=form.get("cf_api_secret", ""),
                    deepseek_api_key=form.get("deepseek_api_key", ""),
                    cf_client=client,
                    source_fingerprint=AUTH.fingerprint_source(_source(request)),
                )

        result = await run_in_threadpool(perform_registration)
    except (
        AuthServiceError,
        CodeforcesClientError,
        CredentialServiceError,
        ValueError,
    ) as exc:
        return _auth_form(
            title="注册",
            action="/auth/register",
            fields=fields,
            submit_label="验证并注册",
            csrf_token=secrets.token_urlsafe(24),
            message=str(exc),
        )
    response = RedirectResponse("/", status_code=303)
    _set_login_cookies(
        response,
        result.issued_session.token,
        result.issued_session.csrf_token,
    )
    return response


async def recover(request: Request) -> Response:
    fields = _registration_fields("新的 AlgoLens 密码")
    if request.method == "GET":
        return _auth_form(
            title="找回密码",
            action="/auth/recover",
            fields=fields,
            submit_label="验证归属并重设",
            csrf_token=secrets.token_urlsafe(24),
        )
    try:
        form = await _form_data(request)
        _validate_form_csrf(request, form)

        def perform_recovery():
            with CodeforcesClient(
                str(SETTINGS.codeforces_api_base_url),
                api_key=form.get("cf_api_key"),
                api_secret=form.get("cf_api_secret"),
                rate_limiter=GLOBAL_CODEFORCES_RATE_LIMITER,
            ) as client:
                return AUTH.recover_password(
                    requested_handle=form.get("handle", ""),
                    new_password=form.get("password", ""),
                    cf_api_key=form.get("cf_api_key", ""),
                    cf_api_secret=form.get("cf_api_secret", ""),
                    deepseek_api_key=form.get("deepseek_api_key", ""),
                    cf_client=client,
                    source_fingerprint=AUTH.fingerprint_source(_source(request)),
                )

        issued = await run_in_threadpool(perform_recovery)
    except (
        AuthServiceError,
        CodeforcesClientError,
        CredentialServiceError,
        ValueError,
    ) as exc:
        return _auth_form(
            title="找回密码",
            action="/auth/recover",
            fields=fields,
            submit_label="验证归属并重设",
            csrf_token=secrets.token_urlsafe(24),
            message=str(exc),
        )
    response = RedirectResponse("/", status_code=303)
    _set_login_cookies(response, issued.token, issued.csrf_token)
    return response


def _authenticated_request(request: Request) -> tuple[str, str]:
    token = request.cookies.get(SESSION_COOKIE, "")
    csrf_token = request.cookies.get(CSRF_COOKIE, "")
    if not token:
        raise SessionInvalidError("请重新登录。")
    AUTH.validate_session(token, touch=False)
    return token, csrf_token


async def account(request: Request) -> Response:
    try:
        token, csrf_token = _authenticated_request(request)
        current_user = AUTH.validate_session(token, touch=False)
        status = CREDENTIALS.get_status(current_user.user_id)
    except AuthServiceError:
        return RedirectResponse("/auth/login", status_code=303)
    status_text = (
        f"CF Key 尾号：{html.escape(status.cf_key_suffix or '未知')}；"
        f"密钥版本：{status.key_version}"
        if status is not None
        else "尚未配置凭据"
    )
    body = (
        f"<p>当前账号：{html.escape(current_user.username)}</p>"
        f"<p>{status_text}</p>"
        "<h2>替换凭据</h2>"
        "<form method='post' action='/auth/account/credentials'>"
        f"<input type='hidden' name='csrf_token' value='{csrf_token}'>"
        + _input("cf_api_key", "新的 Codeforces API Key", password=True)
        + _input("cf_api_secret", "新的 Codeforces API Secret", password=True)
        + _input("deepseek_api_key", "新的 DeepSeek API Key", password=True)
        + _input("current_password", "当前 AlgoLens 密码", password=True)
        + "<p><button type='submit'>验证并替换</button></p></form>"
        + "<form method='post' action='/auth/account/credentials/delete'>"
        f"<input type='hidden' name='csrf_token' value='{csrf_token}'>"
        + _input("current_password", "当前 AlgoLens 密码", password=True)
        + "<p><button type='submit'>删除全部 API 凭据</button></p></form>"
        + "<form method='post' action='/auth/logout'>"
        f"<input type='hidden' name='csrf_token' value='{csrf_token}'>"
        "<p><button type='submit'>退出登录</button></p></form>"
        + "<p><a href='/'>返回 AlgoLens</a></p>"
    )
    return _page("账号与凭据", body)


async def replace_credentials(request: Request) -> Response:
    next_csrf: str | None = None
    try:
        token, _ = _authenticated_request(request)
        form = await _form_data(request)
        next_csrf = AUTH.consume_csrf(token, form.get("csrf_token", ""))
        current_user = AUTH.validate_session(token, touch=False)
        AUTH.verify_current_password(
            current_user.user_id, form.get("current_password", "")
        )
        with CodeforcesClient(
            str(SETTINGS.codeforces_api_base_url),
            api_key=form.get("cf_api_key"),
            api_secret=form.get("cf_api_secret"),
            rate_limiter=GLOBAL_CODEFORCES_RATE_LIMITER,
        ) as client:
            canonical = client.get_user_info(current_user.username)
            submissions = client.get_user_submissions(canonical.handle, count=100)
        if canonical.handle.casefold() != current_user.username.casefold() or not any(
            item.source_code is not None for item in submissions
        ):
            raise RegistrationError("Codeforces 账号归属验证失败。")
        from datetime import datetime, timezone

        CREDENTIALS.replace(
            current_user.user_id,
            cf_api_key=form.get("cf_api_key", ""),
            cf_api_secret=form.get("cf_api_secret", ""),
            deepseek_api_key=form.get("deepseek_api_key", ""),
            cf_verified_at=datetime.now(timezone.utc),
        )
    except (
        AuthServiceError,
        CodeforcesClientError,
        CredentialServiceError,
        ValueError,
    ) as exc:
        response = _page(
            "凭据未更新",
            f"<p role='alert'>{html.escape(str(exc))}</p>"
            "<p><a href='/auth/account'>返回账号页</a></p>",
        )
        if next_csrf is not None:
            _set_csrf_cookie(response, next_csrf)
        return response
    response = RedirectResponse("/auth/account", status_code=303)
    if next_csrf is not None:
        _set_csrf_cookie(response, next_csrf)
    return response


async def delete_credentials(request: Request) -> Response:
    next_csrf: str | None = None
    try:
        token, _ = _authenticated_request(request)
        form = await _form_data(request)
        next_csrf = AUTH.consume_csrf(token, form.get("csrf_token", ""))
        current_user = AUTH.validate_session(token, touch=False)
        AUTH.verify_current_password(
            current_user.user_id, form.get("current_password", "")
        )
        CREDENTIALS.delete(current_user.user_id)
    except (AuthServiceError, CredentialServiceError) as exc:
        response = _page(
            "凭据未删除",
            f"<p role='alert'>{html.escape(str(exc))}</p>"
            "<p><a href='/auth/account'>返回账号页</a></p>",
        )
        if next_csrf is not None:
            _set_csrf_cookie(response, next_csrf)
        return response
    response = RedirectResponse("/auth/account", status_code=303)
    if next_csrf is not None:
        _set_csrf_cookie(response, next_csrf)
    return response


async def logout(request: Request) -> Response:
    try:
        token, _ = _authenticated_request(request)
        form = await _form_data(request)
        AUTH.consume_csrf(token, form.get("csrf_token", ""))
        AUTH.logout(token)
    except (AuthServiceError, CsrfValidationError):
        pass
    response = RedirectResponse("/auth/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    response.delete_cookie(CSRF_COOKIE)
    return response


class AuthenticationMiddleware:
    """Guard Streamlit HTTP and WebSocket scopes with the same DB session."""

    _PUBLIC_PREFIXES = (
        "/auth/",
        "/_stcore/health",
        "/static/",
        "/favicon",
    )

    def __init__(self, app: object) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: object, send: object) -> None:
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)  # type: ignore[misc]
            return
        path = str(scope.get("path", "/"))
        if any(path.startswith(prefix) for prefix in self._PUBLIC_PREFIXES):
            await self.app(scope, receive, send)  # type: ignore[misc]
            return
        cookies = SimpleCookie()
        for name, value in scope.get("headers", []):
            if name.lower() == b"cookie":
                cookies.load(value.decode("latin-1"))
        morsel = cookies.get(SESSION_COOKIE)
        try:
            if morsel is None:
                raise SessionInvalidError("missing session")
            current_user = await run_in_threadpool(
                AUTH.validate_session, morsel.value
            )
        except AuthServiceError:
            if scope_type == "websocket":
                await send({"type": "websocket.close", "code": 4401})  # type: ignore[misc]
            else:
                response = RedirectResponse("/auth/login", status_code=303)
                await response(scope, receive, send)  # type: ignore[arg-type]
            return
        updated = dict(scope)
        updated["headers"] = inject_current_user_headers(
            list(scope.get("headers", [])), current_user
        )
        await self.app(updated, receive, send)  # type: ignore[misc]


class SecurityHeadersMiddleware:
    """Add conservative browser protections to every HTTP response."""

    def __init__(self, app: object) -> None:
        self.app = app

    async def __call__(self, scope: dict, receive: object, send: object) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)  # type: ignore[misc]
            return

        async def send_with_headers(message: dict) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                headers.extend(
                    (
                        (b"x-content-type-options", b"nosniff"),
                        (b"x-frame-options", b"DENY"),
                        (b"referrer-policy", b"same-origin"),
                        (
                            b"strict-transport-security",
                            b"max-age=31536000; includeSubDomains",
                        ),
                    )
                )
                message = {**message, "headers": headers}
            await send(message)  # type: ignore[misc]

        await self.app(scope, receive, send_with_headers)  # type: ignore[misc]


ROUTES = [
    Route("/auth/login", login, methods=["GET", "POST"]),
    Route("/auth/register", register, methods=["GET", "POST"]),
    Route("/auth/recover", recover, methods=["GET", "POST"]),
    Route("/auth/account", account, methods=["GET"]),
    Route(
        "/auth/account/credentials",
        replace_credentials,
        methods=["POST"],
    ),
    Route(
        "/auth/account/credentials/delete",
        delete_credentials,
        methods=["POST"],
    ),
    Route("/auth/logout", logout, methods=["POST"]),
]

app = st.App(
    str(ROOT / "app.py"),
    routes=ROUTES,
    middleware=[
        Middleware(SecurityHeadersMiddleware),
        Middleware(AuthenticationMiddleware),
    ],
)
