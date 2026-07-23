"""Tests for the validated and rate-limited Codeforces API client."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from algolens.cf_client import (
    CodeforcesApiError,
    CodeforcesAuthenticationError,
    CodeforcesClient,
    CodeforcesContestUnavailableError,
    CodeforcesInvalidHandleError,
    CodeforcesRateLimitError,
    CodeforcesResponseError,
    CodeforcesTimeoutError,
    CodeforcesTransportError,
)


class FakeTime:
    """Deterministic clock and sleeper for rate-limit tests."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    fake_time: FakeTime | None = None,
    max_retries: int = 2,
    api_key: str | None = None,
    api_secret: str | None = None,
) -> CodeforcesClient:
    fake_time = fake_time or FakeTime()
    return CodeforcesClient(
        transport=httpx.MockTransport(handler),
        max_retries=max_retries,
        clock=fake_time.monotonic,
        sleeper=fake_time.sleep,
        api_key=api_key,
        api_secret=api_secret,
        unix_time=lambda: 1_784_588_660,
        signature_nonce=lambda: "123456",
    )


def _ok(result: Any) -> httpx.Response:
    return httpx.Response(200, json={"status": "OK", "result": result})


def _problem(*, include_optional: bool = True) -> dict[str, Any]:
    problem: dict[str, Any] = {
        "contestId": 1,
        "index": "A",
        "name": "Theatre Square",
    }
    if include_optional:
        problem.update({"rating": 1000, "tags": ["math"]})
    return problem


def test_user_info_validates_result_and_query() -> None:
    """``user.info`` returns one typed user and sends documented parameters."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/user.info"
        assert request.url.params["handles"] == "tourist"
        assert request.url.params["checkHistoricHandles"] == "false"
        return _ok([{"handle": "tourist", "rating": 3858, "maxRating": 4009}])

    with _client(handler) as client:
        user = client.get_user_info(" tourist ")

    assert user.handle == "tourist"
    assert user.rating == 3858
    assert user.max_rating == 4009


def test_user_status_accepts_missing_rating_and_tags() -> None:
    """Optional problem rating and tags do not invalidate public submissions."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/user.status"
        assert request.url.params["handle"] == "new_user"
        assert request.url.params["from"] == "1"
        assert request.url.params["count"] == "50"
        return _ok(
            [
                {
                    "id": 123,
                    "creationTimeSeconds": 1_700_000_000,
                    "problem": _problem(include_optional=False),
                    "author": {"participantType": "PRACTICE"},
                    "verdict": "OK",
                    "programmingLanguage": "GNU C++17",
                    "passedTestCount": 10,
                    "timeConsumedMillis": 31,
                    "memoryConsumedBytes": 1024,
                }
            ]
        )

    with _client(handler) as client:
        submissions = client.get_user_submissions("new_user", count=50)

    assert len(submissions) == 1
    assert submissions[0].problem.rating is None
    assert submissions[0].problem.tags == []
    assert submissions[0].author is not None
    assert submissions[0].author.participant_type == "PRACTICE"


def test_authenticated_user_status_signs_request_and_validates_own_source() -> None:
    """Authenticated sync follows the official canonical SHA-512 signature."""
    fake_secret = "fake-secret"
    source_code = "// 中文注释\nint main() { return 0; }"

    def handler(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert params["handle"] == "practice_user"
        assert params["includeSources"] == "true"
        assert params["apiKey"] == "fake-key"
        assert params["time"] == "1784588660"
        canonical = (
            "123456/user.status?apiKey=fake-key&count=50&from=1&"
            "handle=practice_user&includeSources=true&time=1784588660#fake-secret"
        )
        expected = "123456" + hashlib.sha512(canonical.encode()).hexdigest()
        assert params["apiSig"] == expected
        return _ok(
            [
                {
                    "id": 123,
                    "creationTimeSeconds": 1_700_000_000,
                    "problem": _problem(),
                    "author": {
                        "participantType": "PRACTICE",
                        "members": [{"handle": "Practice_User"}],
                    },
                    "verdict": "WRONG_ANSWER",
                    "sourceBase64": base64.b64encode(
                        source_code.encode("utf-8")
                    ).decode("ascii"),
                }
            ]
        )

    with _client(
        handler,
        api_key="fake-key",
        api_secret=fake_secret,
    ) as client:
        submissions = client.get_user_submissions("practice_user", count=50)

    assert submissions[0].source_code == source_code


def test_authenticated_user_status_rejects_invalid_source_base64() -> None:
    """Malformed encoded source from Codeforces fails before persistence."""
    payload = [
        {
            "id": 123,
            "creationTimeSeconds": 1_700_000_000,
            "problem": _problem(),
            "author": {"members": [{"handle": "practice_user"}]},
            "sourceBase64": "not-valid-base64%%",
        }
    ]
    with _client(
        lambda request: _ok(payload),
        api_key="fake-key",
        api_secret="fake-secret",
    ) as client:
        with pytest.raises(CodeforcesResponseError, match="响应字段不完整"):
            client.get_user_submissions("practice_user")


def test_authenticated_user_status_rejects_source_owned_by_another_handle() -> None:
    """Even a successful envelope cannot attach another user's source locally."""
    payload = [
        {
            "id": 123,
            "creationTimeSeconds": 1_700_000_000,
            "problem": _problem(),
            "author": {"members": [{"handle": "another_user"}]},
            "sourceBase64": base64.b64encode(
                b"private synthetic source"
            ).decode("ascii"),
        }
    ]
    with _client(
        lambda request: _ok(payload),
        api_key="fake-key",
        api_secret="fake-secret",
    ) as client:
        with pytest.raises(CodeforcesResponseError, match="本人"):
            client.get_user_submissions("practice_user")


@pytest.mark.parametrize(
    "comment",
    [
        "API signature is invalid",
        "time: Difference between request time and server time is too large",
    ],
)
def test_authenticated_rejection_hides_credentials_and_gives_next_step(
    comment: str,
) -> None:
    """Signature and clock failures become one safe actionable auth error."""
    response = httpx.Response(
        200,
        json={"status": "FAILED", "comment": comment},
    )
    with _client(
        lambda request: response,
        api_key="fake-key",
        api_secret="fake-secret",
    ) as client:
        with pytest.raises(CodeforcesAuthenticationError) as captured:
            client.get_user_submissions("practice_user")

    message = str(captured.value)
    assert "系统时间" in message
    assert "fake-key" not in message
    assert "fake-secret" not in message


def test_client_rejects_partial_codeforces_credentials() -> None:
    """A caller cannot accidentally send an API key without its secret."""
    with pytest.raises(ValueError, match="together"):
        CodeforcesClient(api_key="fake-key")


def test_user_status_allows_empty_history() -> None:
    """A valid handle with no submissions returns an empty list."""
    with _client(lambda request: _ok([])) as client:
        assert client.get_user_submissions("new_user") == []


def test_problemset_validates_problems_statistics_and_tags_query() -> None:
    """``problemset.problems`` validates both result arrays."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/problemset.problems"
        assert request.url.params["tags"] == "math;greedy"
        return _ok(
            {
                "problems": [_problem(include_optional=False)],
                "problemStatistics": [
                    {"contestId": 1, "index": "A", "solvedCount": 100_000}
                ],
            }
        )

    with _client(handler) as client:
        problemset = client.get_problemset(["math", " greedy "])

    assert problemset.problems[0].tags == []
    assert problemset.problem_statistics[0].solved_count == 100_000


def test_contest_lookup_uses_only_public_regular_contests() -> None:
    """Contest phase lookup explicitly excludes Gym/private authenticated data."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/contest.list"
        assert request.url.params["gym"] == "false"
        return _ok(
            [
                {
                    "id": 1,
                    "name": "Codeforces Beta Round 1",
                    "type": "CF",
                    "phase": "FINISHED",
                    "durationSeconds": 7200,
                }
            ]
        )

    with _client(handler) as client:
        contest = client.get_contest(1)

    assert contest.id == 1
    assert contest.phase == "FINISHED"


def test_contest_lookup_rejects_id_absent_from_public_regular_list() -> None:
    """A Gym, private, or unknown ID shares one safe unavailable result."""
    with _client(lambda request: _ok([])) as client:
        with pytest.raises(CodeforcesContestUnavailableError, match="普通公开"):
            client.get_contest(100001)


def test_failed_invalid_handle_has_specific_error() -> None:
    """A Codeforces FAILED response for an unknown user is actionable."""
    response = httpx.Response(
        200,
        json={
            "status": "FAILED",
            "comment": "handles: User with handle missing_user not found",
        },
    )
    with _client(lambda request: response) as client:
        with pytest.raises(CodeforcesInvalidHandleError, match="missing_user"):
            client.get_user_info("missing_user")


def test_other_failed_response_preserves_api_error_type() -> None:
    """Non-handle API rejections remain distinguishable from bad data."""
    response = httpx.Response(
        200, json={"status": "FAILED", "comment": "count: Field should be less"}
    )
    with _client(lambda request: response) as client:
        with pytest.raises(CodeforcesApiError):
            client.get_user_submissions("tourist")


def test_timeout_retries_are_bounded_and_rate_limited() -> None:
    """Timeouts retry only the configured number of times."""
    fake_time = FakeTime()
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ReadTimeout("timed out", request=request)

    with _client(handler, fake_time=fake_time, max_retries=1) as client:
        with pytest.raises(CodeforcesTimeoutError):
            client.get_user_info("tourist")

    assert attempts == 2
    assert fake_time.sleeps == [2.0]


def test_rate_limit_response_retries_then_succeeds() -> None:
    """HTTP 429 triggers a bounded retry while preserving two-second spacing."""
    fake_time = FakeTime()
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429)
        return _ok([{"handle": "tourist"}])

    with _client(handler, fake_time=fake_time, max_retries=1) as client:
        assert client.get_user_info("tourist").handle == "tourist"

    assert attempts == 2
    assert fake_time.sleeps == [2.0]


def test_persistent_rate_limit_has_specific_error() -> None:
    """A persistent HTTP 429 becomes a specific rate-limit error."""
    with _client(lambda request: httpx.Response(429), max_retries=1) as client:
        with pytest.raises(CodeforcesRateLimitError):
            client.get_problemset()


def test_server_error_retries_then_succeeds() -> None:
    """Transient server failures are retried but never indefinitely."""
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503)
        return _ok([])

    with _client(handler, max_retries=1) as client:
        assert client.get_user_submissions("tourist") == []
    assert attempts == 2


def test_network_failure_has_transport_error() -> None:
    """Connection failures are retried and then normalized."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    with _client(handler, max_retries=1) as client:
        with pytest.raises(CodeforcesTransportError):
            client.get_problemset()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={"result": []}),
        httpx.Response(200, json={"status": "OK"}),
        httpx.Response(200, json={"status": "UNKNOWN", "result": []}),
    ],
)
def test_malformed_envelope_is_rejected(response: httpx.Response) -> None:
    """Invalid JSON, status, or missing results never reach business code."""
    with _client(lambda request: response) as client:
        with pytest.raises(CodeforcesResponseError):
            client.get_user_submissions("tourist")


def test_missing_required_result_field_is_rejected() -> None:
    """Pydantic rejects incomplete submission objects."""
    incomplete_submission = {"id": 123, "problem": _problem()}
    with _client(lambda request: _ok([incomplete_submission])) as client:
        with pytest.raises(CodeforcesResponseError, match="字段不完整"):
            client.get_user_submissions("tourist")


def test_two_public_calls_are_spaced_by_two_seconds() -> None:
    """Successful consecutive calls also obey the project rate limit."""
    fake_time = FakeTime()
    with _client(lambda request: _ok([]), fake_time=fake_time) as client:
        client.get_user_submissions("tourist")
        client.get_user_submissions("tourist")

    assert fake_time.sleeps == [2.0]
