"""Validated, rate-limited client for the public Codeforces API."""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from algolens.models import (
    CodeforcesContest,
    CodeforcesProblemset,
    CodeforcesSubmission,
    CodeforcesUser,
)


class CodeforcesClientError(RuntimeError):
    """Base class for errors that callers can safely handle and explain."""


class CodeforcesInvalidHandleError(CodeforcesClientError):
    """Raised when Codeforces cannot find the requested handle."""


class CodeforcesContestUnavailableError(CodeforcesClientError):
    """Raised when an ID is not an anonymous public regular contest."""


class CodeforcesRateLimitError(CodeforcesClientError):
    """Raised when Codeforces keeps rejecting requests as too frequent."""


class CodeforcesTimeoutError(CodeforcesClientError):
    """Raised after all timeout retries have been exhausted."""


class CodeforcesTransportError(CodeforcesClientError):
    """Raised after HTTP or network retries have been exhausted."""


class CodeforcesResponseError(CodeforcesClientError):
    """Raised when Codeforces returns malformed or incomplete data."""


class CodeforcesAuthenticationError(CodeforcesClientError):
    """Raised when Codeforces rejects a signed request without exposing details."""


class CodeforcesApiError(CodeforcesClientError):
    """Raised when a valid Codeforces envelope has status ``FAILED``."""

    def __init__(self, endpoint: str, comment: str | None) -> None:
        self.endpoint = endpoint
        self.comment = comment
        super().__init__(f"Codeforces API rejected {endpoint}: {comment or 'no comment'}")


class _ApiEnvelope(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str
    result: Any = None
    comment: str | None = None


class CodeforcesRateLimiter:
    """Process-wide request scheduler enforcing Codeforces' two-second rule."""

    def __init__(
        self,
        *,
        min_interval_seconds: float = 2.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if min_interval_seconds < 2.0:
            raise ValueError("min_interval_seconds must be at least 2 seconds")
        self._min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._sleeper = sleeper
        self._last_request_at: float | None = None
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Wait until the next process-wide request slot is available."""
        with self._lock:
            now = self._clock()
            if self._last_request_at is not None:
                remaining = (
                    self._min_interval_seconds
                    - (now - self._last_request_at)
                )
                if remaining > 0:
                    self._sleeper(remaining)
                    now = self._clock()
            self._last_request_at = now


GLOBAL_CODEFORCES_RATE_LIMITER = CodeforcesRateLimiter()


class CodeforcesClient:
    """Call public Codeforces endpoints with validation and bounded retries."""

    def __init__(
        self,
        base_url: str = "https://codeforces.com/api",
        *,
        timeout_seconds: float = 10.0,
        max_retries: int = 2,
        min_interval_seconds: float = 2.0,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        api_key: str | None = None,
        api_secret: str | None = None,
        unix_time: Callable[[], int] = lambda: int(time.time()),
        signature_nonce: Callable[[], str] = lambda: secrets.token_hex(3),
        rate_limiter: CodeforcesRateLimiter | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")
        if min_interval_seconds < 2.0:
            raise ValueError("min_interval_seconds must be at least 2 seconds")
        clean_api_key = api_key.strip() if api_key is not None else None
        clean_api_secret = api_secret.strip() if api_secret is not None else None
        clean_api_key = clean_api_key or None
        clean_api_secret = clean_api_secret or None
        if (clean_api_key is None) != (clean_api_secret is None):
            raise ValueError("api_key and api_secret must be configured together")

        self._max_attempts = max_retries + 1
        self._min_interval_seconds = min_interval_seconds
        self._clock = clock
        self._sleeper = sleeper
        self._api_key = clean_api_key
        self._api_secret = clean_api_secret
        self._unix_time = unix_time
        self._signature_nonce = signature_nonce
        self._last_request_at: float | None = None
        self._rate_limit_lock = threading.Lock()
        self._shared_rate_limiter = rate_limiter
        self._http = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/",
            timeout=timeout_seconds,
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "AlgoLens/0.1"},
        )

    def __enter__(self) -> CodeforcesClient:
        """Return this client for use as a context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the underlying HTTP connection pool."""
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._http.close()

    @property
    def authenticated(self) -> bool:
        """Return whether this client can request the configured owner's sources."""
        return self._api_key is not None and self._api_secret is not None

    def get_user_info(self, handle: str) -> CodeforcesUser:
        """Return the current public profile for one Codeforces handle."""
        clean_handle = self._validate_handle(handle)
        result = self._request_for_handle(
            "user.info",
            clean_handle,
            params={"handles": clean_handle, "checkHistoricHandles": "false"},
        )
        users = self._validate_result(result, list[CodeforcesUser], "user.info")
        if len(users) != 1:
            raise CodeforcesResponseError(
                "Codeforces user.info 返回的用户数量不正确，请稍后重试。"
            )
        return users[0]

    def get_user_submissions(
        self,
        handle: str,
        *,
        from_index: int = 1,
        count: int = 1000,
    ) -> list[CodeforcesSubmission]:
        """Return a validated page from the ``user.status`` endpoint."""
        clean_handle = self._validate_handle(handle)
        if from_index < 1:
            raise ValueError("from_index must be at least 1")
        if count < 1:
            raise ValueError("count must be at least 1")

        params: dict[str, Any] = {
            "handle": clean_handle,
            "from": from_index,
            "count": count,
        }
        if self.authenticated:
            params["includeSources"] = "true"
        result = self._request_for_handle(
            "user.status",
            clean_handle,
            params=params,
            authenticated=self.authenticated,
        )
        submissions = self._validate_result(
            result, list[CodeforcesSubmission], "user.status"
        )
        self._validate_source_ownership(clean_handle, submissions)
        return submissions

    def get_problemset(
        self, tags: Sequence[str] | None = None
    ) -> CodeforcesProblemset:
        """Return validated problems and statistics from ``problemset.problems``."""
        params: dict[str, str] = {}
        if tags:
            clean_tags = [tag.strip() for tag in tags if tag.strip()]
            if clean_tags:
                params["tags"] = ";".join(clean_tags)
        result = self._request("problemset.problems", params=params)
        return self._validate_result(result, CodeforcesProblemset, "problemset.problems")

    def get_contest(self, contest_id: int) -> CodeforcesContest:
        """Return one anonymous public regular contest for phase validation."""
        if contest_id <= 0:
            raise ValueError("contest_id must be positive")
        result = self._request("contest.list", params={"gym": "false"})
        contests = self._validate_result(
            result,
            list[CodeforcesContest],
            "contest.list",
        )
        contest = next((item for item in contests if item.id == contest_id), None)
        if contest is None:
            raise CodeforcesContestUnavailableError(
                "该比赛不是可匿名访问的普通公开 Codeforces 比赛，"
                "请改为手动填写复盘材料。"
            )
        return contest

    def _request_for_handle(
        self,
        endpoint: str,
        handle: str,
        *,
        params: dict[str, Any],
        authenticated: bool = False,
    ) -> Any:
        try:
            return self._request(
                endpoint,
                params=params,
                authenticated=authenticated,
            )
        except CodeforcesApiError as exc:
            comment = (exc.comment or "").lower()
            if "not found" in comment or "invalid handle" in comment:
                raise CodeforcesInvalidHandleError(
                    f"找不到 Codeforces Handle“{handle}”，请检查拼写后重试。"
                ) from exc
            raise

    def _request(
        self,
        endpoint: str,
        *,
        params: dict[str, Any],
        authenticated: bool = False,
    ) -> Any:
        for attempt in range(1, self._max_attempts + 1):
            self._wait_for_request_slot()
            request_params = (
                self._build_authenticated_params(endpoint, params)
                if authenticated
                else params
            )
            try:
                response = self._http.get(endpoint, params=request_params)
            except httpx.TimeoutException as exc:
                if attempt < self._max_attempts:
                    continue
                raise CodeforcesTimeoutError(
                    "连接 Codeforces 超时，请检查网络后重试。"
                ) from exc
            except httpx.RequestError as exc:
                if attempt < self._max_attempts:
                    continue
                raise CodeforcesTransportError(
                    "无法连接 Codeforces，请检查网络后重试。"
                ) from exc

            if response.status_code == 429:
                if attempt < self._max_attempts:
                    continue
                raise CodeforcesRateLimitError(
                    "Codeforces 请求过于频繁，请稍后重试。"
                )
            if response.status_code >= 500:
                if attempt < self._max_attempts:
                    continue
                raise CodeforcesTransportError(
                    "Codeforces 服务暂时不可用，请稍后重试。"
                )
            if response.is_error:
                raise CodeforcesTransportError(
                    f"Codeforces 请求失败（HTTP {response.status_code}），请稍后重试。"
                )

            envelope = self._parse_envelope(response, endpoint)
            if envelope.status == "FAILED":
                comment = (envelope.comment or "").lower()
                if "limit exceeded" in comment or "too many requests" in comment:
                    if attempt < self._max_attempts:
                        continue
                    raise CodeforcesRateLimitError(
                        "Codeforces 请求过于频繁，请稍后重试。"
                    )
                if authenticated:
                    raise CodeforcesAuthenticationError(
                        "Codeforces 认证失败，请检查本地 API Key/Secret 和系统时间后重试。"
                    )
                raise CodeforcesApiError(endpoint, envelope.comment)
            if envelope.status != "OK":
                raise CodeforcesResponseError(
                    "Codeforces 返回了未知状态，请稍后重试。"
                )
            if "result" not in envelope.model_fields_set:
                raise CodeforcesResponseError(
                    "Codeforces 响应缺少 result 字段，请稍后重试。"
                )
            return envelope.result

        raise AssertionError("request retry loop exited unexpectedly")

    def _build_authenticated_params(
        self,
        endpoint: str,
        params: dict[str, Any],
    ) -> dict[str, Any]:
        """Add a fresh Codeforces SHA-512 signature for one HTTP attempt."""
        if self._api_key is None or self._api_secret is None:
            raise ValueError("authenticated request requires credentials")
        nonce = self._signature_nonce()
        if len(nonce) != 6:
            raise ValueError("Codeforces signature nonce must contain six characters")
        signed_params = {
            **params,
            "apiKey": self._api_key,
            "time": int(self._unix_time()),
        }
        canonical_query = urlencode(sorted(signed_params.items()))
        signature_input = (
            f"{nonce}/{endpoint}?{canonical_query}#{self._api_secret}"
        )
        digest = hashlib.sha512(signature_input.encode("utf-8")).hexdigest()
        return {**signed_params, "apiSig": f"{nonce}{digest}"}

    def _validate_source_ownership(
        self,
        handle: str,
        submissions: list[CodeforcesSubmission],
    ) -> None:
        """Reject any returned source not attributed to the requested account."""
        source_submissions = [
            submission
            for submission in submissions
            if submission.source_code is not None
        ]
        if not source_submissions:
            return
        if not self.authenticated:
            raise CodeforcesResponseError(
                "Codeforces 匿名响应意外包含源码，已拒绝保存。"
            )
        expected_handle = handle.casefold()
        for submission in source_submissions:
            members = submission.author.members if submission.author else []
            if not any(
                member.handle.casefold() == expected_handle for member in members
            ):
                raise CodeforcesResponseError(
                    "Codeforces 返回的源码无法确认属于本人，已拒绝保存。"
                )

    def _wait_for_request_slot(self) -> None:
        if self._shared_rate_limiter is not None:
            self._shared_rate_limiter.acquire()
            return
        with self._rate_limit_lock:
            now = self._clock()
            if self._last_request_at is not None:
                remaining = self._min_interval_seconds - (now - self._last_request_at)
                if remaining > 0:
                    self._sleeper(remaining)
                    now = self._clock()
            self._last_request_at = now

    @staticmethod
    def _parse_envelope(response: httpx.Response, endpoint: str) -> _ApiEnvelope:
        try:
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("top-level response is not an object")
            return _ApiEnvelope.model_validate(payload)
        except (ValueError, ValidationError) as exc:
            raise CodeforcesResponseError(
                f"Codeforces {endpoint} 返回了无法解析的数据，请稍后重试。"
            ) from exc

    @staticmethod
    def _validate_result(result: Any, result_type: Any, endpoint: str) -> Any:
        try:
            return TypeAdapter(result_type).validate_python(result)
        except ValidationError as exc:
            raise CodeforcesResponseError(
                f"Codeforces {endpoint} 响应字段不完整，请稍后重试。"
            ) from exc

    @staticmethod
    def _validate_handle(handle: str) -> str:
        clean_handle = handle.strip()
        if not clean_handle:
            raise CodeforcesInvalidHandleError(
                "Codeforces Handle 不能为空，请输入后重试。"
            )
        return clean_handle
