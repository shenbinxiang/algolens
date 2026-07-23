"""Tests for the mocked OpenAI-compatible DeepSeek client."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator

import httpx
import pytest
from openai import OpenAI

from algolens.config import Settings
from algolens.prompts import TutorPrompt
from algolens.tutor_agent import (
    DeepSeekAuthenticationError,
    DeepSeekClient,
    DeepSeekConfigurationError,
    DeepSeekRateLimitError,
    DeepSeekResponseError,
    DeepSeekTimeoutError,
    DeepSeekTransportError,
)

FAKE_KEY = "test-only-key"


def _prompt() -> TutorPrompt:
    """Return a synthetic prompt without real user code or credentials."""
    return TutorPrompt(
        prompt_version="tutor-system-v1",
        system_prompt="system rules",
        user_context="synthetic review context",
    )


def _response(
    *,
    content: str | None = '{"next_question":"最小输入呢？"}',
    include_usage: bool = True,
    reasoning_content: str | None = None,
) -> dict[str, object]:
    """Build an OpenAI-compatible chat completion response."""
    payload: dict[str, object] = {
        "id": "mock-completion",
        "object": "chat.completion",
        "created": 1_700_000_000,
        "model": "deepseek-v4-flash",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "reasoning_content": reasoning_content,
                },
                "finish_reason": "stop",
            }
        ],
    }
    if include_usage:
        payload["usage"] = {
            "prompt_tokens": 80,
            "completion_tokens": 20,
            "total_tokens": 100,
        }
    return payload


def _settings(**overrides: object) -> Settings:
    """Return validated test settings with explicit model routing."""
    values: dict[str, object] = {
        "deepseek_api_key": FAKE_KEY,
        "deepseek_base_url": "https://api.deepseek.test",
        "deepseek_model_fast": "fast-model",
        "deepseek_model_pro": "pro-model",
    }
    values.update(overrides)
    return Settings.model_validate(values)


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    settings: Settings | None = None,
    clock: Callable[[], float] | None = None,
) -> DeepSeekClient:
    """Create the production SDK over a transport that never reaches the network."""
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    sdk_client = OpenAI(
        api_key=FAKE_KEY,
        base_url="https://api.deepseek.test",
        http_client=http_client,
        max_retries=0,
    )
    if clock is None:
        return DeepSeekClient(
            settings or _settings(),
            sdk_client=sdk_client,
            timeout_seconds=7.5,
        )
    return DeepSeekClient(
        settings or _settings(),
        sdk_client=sdk_client,
        timeout_seconds=7.5,
        clock=clock,
    )


def test_fast_call_requests_json_and_returns_traceable_result() -> None:
    """A successful call uses JSON mode and returns safe persistence metadata."""
    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/chat/completions"
        assert request.extensions["timeout"] == {
            "connect": 7.5,
            "read": 7.5,
            "write": 7.5,
            "pool": 7.5,
        }
        captured_body.update(json.loads(request.content))
        return httpx.Response(200, json=_response())

    times: Iterator[float] = iter((10.0, 10.125))
    with _client(handler, clock=lambda: next(times)) as client:
        result = client.complete(_prompt())

    assert captured_body["model"] == "fast-model"
    assert captured_body["thinking"] == {"type": "disabled"}
    assert captured_body["response_format"] == {"type": "json_object"}
    assert captured_body["messages"] == [
        {"role": "system", "content": "system rules"},
        {"role": "user", "content": "synthetic review context"},
    ]
    assert result.model == "fast-model"
    assert result.raw_output == '{"next_question":"最小输入呢？"}'
    assert result.prompt_version == "tutor-system-v1"
    assert result.latency_ms == 125
    assert result.input_tokens == 80
    assert result.output_tokens == 20
    assert result.input_summary == {
        "message_count": 2,
        "system_prompt_chars": 12,
        "user_context_chars": 24,
        "thinking_mode": "fast",
    }

    draft = result.to_agent_run_draft(session_id=3)
    assert draft.session_id == 3
    assert draft.raw_output == result.raw_output
    assert draft.validation_status == "failed"
    assert FAKE_KEY not in json.dumps(draft.input_summary)


def test_pro_call_uses_configured_deep_model() -> None:
    """The explicit pro tier selects the configured diagnostic model."""
    requested_bodies: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_bodies.append(json.loads(request.content))
        return httpx.Response(200, json=_response(include_usage=False))

    with _client(handler) as client:
        result = client.complete(_prompt(), model_tier="pro")

    assert requested_bodies[0]["model"] == "pro-model"
    assert requested_bodies[0]["thinking"] == {"type": "enabled"}
    assert result.model == "pro-model"
    assert result.input_summary["thinking_mode"] == "deep"
    assert result.input_tokens is None
    assert result.output_tokens is None


def test_default_timeout_is_five_minutes_only_for_deep_mode() -> None:
    """Fast calls keep 30 seconds while deep calls can wait up to five minutes."""
    requested_timeouts: dict[str, float] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requested_timeouts[body["model"]] = request.extensions["timeout"]["read"]
        return httpx.Response(200, json=_response())

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    sdk_client = OpenAI(
        api_key=FAKE_KEY,
        base_url="https://api.deepseek.test",
        http_client=http_client,
        max_retries=0,
    )
    with DeepSeekClient(_settings(), sdk_client=sdk_client) as client:
        client.complete(_prompt(), model_tier="fast")
        client.complete(_prompt(), model_tier="pro")

    assert requested_timeouts == {
        "fast-model": 30.0,
        "pro-model": 300.0,
    }


def test_reasoning_content_is_discarded_before_result_or_persistence() -> None:
    """Private model reasoning never crosses the DeepSeek client boundary."""
    private_reasoning = "private-chain-of-thought-must-not-be-saved"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_response(reasoning_content=private_reasoning),
        )

    with _client(handler) as client:
        result = client.complete(_prompt(), model_tier="pro")

    assert private_reasoning not in result.model_dump_json()
    assert private_reasoning not in result.to_agent_run_draft(1).model_dump_json()


def test_missing_api_key_stops_before_client_creation() -> None:
    """Review calls fail clearly while the rest of the app may remain available."""
    with pytest.raises(DeepSeekConfigurationError, match="API Key"):
        DeepSeekClient(Settings())


def test_unknown_model_tier_is_rejected_before_request() -> None:
    """Only the documented fast and pro routes can reach the provider."""
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(200, json=_response())

    with _client(handler) as client:
        with pytest.raises(ValueError, match="model_tier"):
            client.complete(_prompt(), model_tier="unknown")

    assert request_count == 0


def test_timeout_is_mapped_to_safe_domain_error() -> None:
    """SDK timeout details do not expose prompts, code, or authorization data."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("mock timeout", request=request)

    with _client(handler) as client:
        with pytest.raises(DeepSeekTimeoutError, match="超时") as captured:
            client.complete(_prompt())

    assert FAKE_KEY not in str(captured.value)
    assert "synthetic review context" not in str(captured.value)


def test_deep_timeout_names_the_five_minute_limit() -> None:
    """A slow Pro request is distinguished from a connection failure."""
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("mock timeout", request=request)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    sdk_client = OpenAI(
        api_key=FAKE_KEY,
        base_url="https://api.deepseek.test",
        http_client=http_client,
        max_retries=0,
    )
    with DeepSeekClient(_settings(), sdk_client=sdk_client) as client:
        with pytest.raises(
            DeepSeekTimeoutError,
            match=r"深度思考超时.*5 分钟",
        ):
            client.complete(_prompt(), model_tier="pro")


@pytest.mark.parametrize(
    ("status_code", "error_type", "message"),
    [
        (401, DeepSeekAuthenticationError, "API Key"),
        (429, DeepSeekRateLimitError, "频繁"),
        (500, DeepSeekTransportError, "暂时不可用"),
    ],
)
def test_http_failures_have_actionable_safe_errors(
    status_code: int,
    error_type: type[Exception],
    message: str,
) -> None:
    """Provider status failures become stable errors suitable for the UI."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code,
            json={"error": {"message": "provider detail must stay hidden"}},
        )

    with _client(handler) as client:
        with pytest.raises(error_type, match=message) as captured:
            client.complete(_prompt())

    assert "provider detail" not in str(captured.value)


@pytest.mark.parametrize("content", [None, "", "   "])
def test_empty_assistant_content_is_rejected(content: str | None) -> None:
    """An empty provider choice never becomes a displayable Tutor answer."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_response(content=content))

    with _client(handler) as client:
        with pytest.raises(DeepSeekResponseError, match="空回复"):
            client.complete(_prompt())


def test_missing_assistant_choice_is_rejected() -> None:
    """A malformed successful response is rejected before business logic sees it."""
    def handler(request: httpx.Request) -> httpx.Response:
        payload = _response()
        payload["choices"] = []
        return httpx.Response(200, json=payload)

    with _client(handler) as client:
        with pytest.raises(DeepSeekResponseError, match="格式不完整"):
            client.complete(_prompt())
