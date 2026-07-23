"""OpenAI-compatible DeepSeek client for the guided-review workflow."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Literal

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    OpenAI,
    OpenAIError,
    RateLimitError,
)
from openai.types.chat import ChatCompletion
from pydantic import ValidationError

from algolens.config import Settings
from algolens.models import DeepSeekCallResult, ThinkingMode
from algolens.prompts import TutorPrompt

ModelTier = Literal["fast", "pro"]


def model_tier_for_thinking_mode(thinking_mode: ThinkingMode) -> ModelTier:
    """Map the user-facing mode to the configured fast/pro model route."""
    if thinking_mode == "fast":
        return "fast"
    if thinking_mode == "deep":
        return "pro"
    raise ValueError("thinking_mode must be fast or deep")


class DeepSeekClientError(RuntimeError):
    """Base class for safe DeepSeek failures handled by the review service."""


class DeepSeekConfigurationError(DeepSeekClientError):
    """Raised when the review feature lacks usable provider configuration."""


class DeepSeekAuthenticationError(DeepSeekClientError):
    """Raised when DeepSeek rejects the configured credential."""


class DeepSeekRateLimitError(DeepSeekClientError):
    """Raised when DeepSeek keeps rejecting requests as too frequent."""


class DeepSeekTimeoutError(DeepSeekClientError):
    """Raised when a model call exceeds its explicit timeout."""


class DeepSeekTransportError(DeepSeekClientError):
    """Raised when the provider cannot return a successful HTTP response."""


class DeepSeekResponseError(DeepSeekClientError):
    """Raised when a successful HTTP response contains no usable model text."""


class DeepSeekClient:
    """Call configured fast/pro DeepSeek models through the OpenAI SDK boundary."""

    def __init__(
        self,
        settings: Settings,
        *,
        timeout_seconds: float | None = None,
        max_retries: int = 0,
        sdk_client: OpenAI | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if settings.deepseek_api_key is None:
            raise DeepSeekConfigurationError(
                "未配置 DeepSeek API Key，添加后才能使用题目复盘。"
            )
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if max_retries < 0:
            raise ValueError("max_retries must not be negative")

        self._timeout_seconds: dict[ModelTier, float] = (
            {
                "fast": timeout_seconds,
                "pro": timeout_seconds,
            }
            if timeout_seconds is not None
            else {
                "fast": float(settings.deepseek_timeout_fast_seconds),
                "pro": float(settings.deepseek_timeout_deep_seconds),
            }
        )
        self._clock = clock
        self._models: dict[ModelTier, str] = {
            "fast": settings.deepseek_model_fast,
            "pro": settings.deepseek_model_pro,
        }
        self._sdk = sdk_client or OpenAI(
            api_key=settings.deepseek_api_key.get_secret_value(),
            base_url=str(settings.deepseek_base_url),
            timeout=max(self._timeout_seconds.values()),
            max_retries=max_retries,
        )

    def __enter__(self) -> DeepSeekClient:
        """Return this client for use as a context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the underlying SDK HTTP connection pool."""
        self.close()

    def close(self) -> None:
        """Close the underlying SDK HTTP connection pool."""
        self._sdk.close()

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: ModelTier = "fast",
    ) -> DeepSeekCallResult:
        """Request one JSON object and return text plus safe call metadata."""
        if model_tier not in self._models:
            raise ValueError("model_tier must be fast or pro")
        model = self._models[model_tier]
        thinking_mode: ThinkingMode = "fast" if model_tier == "fast" else "deep"
        thinking_type = "disabled" if thinking_mode == "fast" else "enabled"
        timeout_seconds = self._timeout_seconds[model_tier]
        messages = prompt.as_chat_messages()
        started_at = self._clock()
        try:
            completion = self._sdk.chat.completions.create(
                model=model,
                messages=messages,
                response_format={"type": "json_object"},
                extra_body={"thinking": {"type": thinking_type}},
                timeout=timeout_seconds,
            )
        except AuthenticationError as exc:
            raise DeepSeekAuthenticationError(
                "DeepSeek API Key 无效，请检查配置后重试。"
            ) from exc
        except RateLimitError as exc:
            raise DeepSeekRateLimitError(
                "DeepSeek 请求过于频繁，请稍后重试。"
            ) from exc
        except APITimeoutError as exc:
            timeout_text = (
                f"{timeout_seconds / 60:g} 分钟"
                if timeout_seconds >= 60 and timeout_seconds % 60 == 0
                else f"{timeout_seconds:g} 秒"
            )
            mode_text = (
                "深度思考" if thinking_mode == "deep" else "快速响应"
            )
            raise DeepSeekTimeoutError(
                f"DeepSeek {mode_text}超时：超过 {timeout_text}仍未返回，"
                "可以重试或切换思考模式。"
            ) from exc
        except APIConnectionError as exc:
            raise DeepSeekTransportError(
                "无法连接 DeepSeek，请检查网络后重试。"
            ) from exc
        except APIStatusError as exc:
            raise DeepSeekTransportError(
                "DeepSeek 服务暂时不可用，请稍后重试。"
            ) from exc
        except OpenAIError as exc:
            raise DeepSeekTransportError(
                "DeepSeek 调用失败，请稍后重试。"
            ) from exc

        latency_ms = max(0, round((self._clock() - started_at) * 1000))
        raw_output = self._extract_output(completion)
        usage = completion.usage
        try:
            return DeepSeekCallResult(
                model=model,
                prompt_version=prompt.prompt_version,
                raw_output=raw_output,
                input_summary={
                    "message_count": len(messages),
                    "system_prompt_chars": len(prompt.system_prompt),
                    "user_context_chars": len(prompt.user_context),
                    "thinking_mode": thinking_mode,
                },
                latency_ms=latency_ms,
                input_tokens=usage.prompt_tokens if usage is not None else None,
                output_tokens=(
                    usage.completion_tokens if usage is not None else None
                ),
            )
        except ValidationError as exc:
            raise DeepSeekResponseError(
                "DeepSeek 返回的调用数据无效，请稍后重试。"
            ) from exc

    @staticmethod
    def _extract_output(completion: ChatCompletion) -> str:
        try:
            first_choice = completion.choices[0]
            content = first_choice.message.content
        except IndexError as exc:
            raise DeepSeekResponseError(
                "DeepSeek 返回格式不完整，请稍后重试。"
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise DeepSeekResponseError(
                "DeepSeek 返回了空回复，请稍后重试。"
            )
        return content.strip()
