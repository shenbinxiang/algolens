"""Deterministic validation for model outputs and anti-spoiler rules."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import TypeVar, get_args

from pydantic import BaseModel, ValidationError

from algolens.models import (
    ReviewErrorType,
    ReviewSummaryOutput,
    TutorTurnOutput,
)

_OutputModel = TypeVar("_OutputModel", bound=BaseModel)
_REVIEW_ERROR_TYPE_TEXT = "、".join(get_args(ReviewErrorType))

_FULL_SUBMISSION_PATTERNS = (
    re.compile(r"#\s*include\s*[<\"]", re.IGNORECASE),
    re.compile(r"\busing\s+namespace\s+std\b", re.IGNORECASE),
    re.compile(r"\b(?:int|signed)\s+main\s*\(", re.IGNORECASE),
)
_COMPLETE_SOLUTION_PATTERN = re.compile(
    r"完整(?:正确)?(?:代码|解法)如下|可直接提交的?(?:代码|解法)|"
    r"AC\s*代码如下|最终答案如下",
    re.IGNORECASE,
)
_UNVERIFIED_EXECUTION_PATTERN = re.compile(
    r"(?:代码|测试|样例).{0,18}(?:一定|必然|确认|已经|已).{0,8}"
    r"(?:失败|通过|出错)",
    re.IGNORECASE,
)


class AgentOutputValidationError(ValueError):
    """A safe collection of deterministic errors without raw model content."""

    def __init__(self, errors: Sequence[str]) -> None:
        safe_errors = tuple(errors) or ("输出校验失败",)
        self.errors = safe_errors
        super().__init__("Agent 输出校验失败：" + "；".join(safe_errors))


def validate_tutor_turn(
    raw_output: str,
) -> TutorTurnOutput:
    """Validate only the transport shape and core safety of a Tutor reply."""
    output = _parse_output(raw_output, TutorTurnOutput)
    errors = _minimal_safety_errors(output.response)
    if errors:
        raise AgentOutputValidationError(errors)
    return output


def validate_review_summary(
    raw_output: str,
    *,
    source_line_count: int,
) -> ReviewSummaryOutput:
    """Validate one final diagnosis before it can become candidate memory."""
    if source_line_count <= 0:
        raise ValueError("source_line_count must be positive")
    output = _parse_output(raw_output, ReviewSummaryOutput)
    errors: list[str] = []

    invalid_lines = sorted(
        {item.line for item in output.evidence if item.line > source_line_count}
    )
    if invalid_lines:
        errors.append("证据行号超出用户代码范围")
    if output.primary_error != "信息不足" and not output.evidence:
        errors.append("具体错因必须提供至少一条代码证据")

    if output.primary_error in output.secondary_errors:
        errors.append("主要错因不能同时出现在次要错因中")
    if len(set(output.secondary_errors)) != len(output.secondary_errors):
        errors.append("次要错因不能重复")
    if any(not question.strip() for question in output.reflection_questions):
        errors.append("反思问题不能为空")

    errors.extend(
        _minimal_safety_errors(
            "\n".join(
                (
                    output.summary,
                    *(item.reason for item in output.evidence),
                    *output.reflection_questions,
                    output.next_action,
                )
            )
        )
    )
    if errors:
        raise AgentOutputValidationError(errors)
    return output


def _parse_output(raw_output: str, model: type[_OutputModel]) -> _OutputModel:
    if not isinstance(raw_output, str) or not raw_output.strip():
        raise AgentOutputValidationError(("模型返回了空输出",))
    try:
        payload = json.loads(raw_output)
    except (json.JSONDecodeError, ValueError) as exc:
        raise AgentOutputValidationError(("模型输出不是有效 JSON",)) from exc
    if not isinstance(payload, dict):
        raise AgentOutputValidationError(("模型输出必须是一个 JSON 对象",))
    try:
        return model.model_validate_json(raw_output)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False)
        if any(
            "evidence" in item["loc"] and "line" in item["loc"]
            for item in errors
        ):
            safe_error = "证据行号必须是正整数"
        elif model is ReviewSummaryOutput and any(
            item["type"] == "literal_error"
            and item["loc"]
            and item["loc"][0] in {"primary_error", "secondary_errors"}
            for item in errors
        ):
            safe_error = (
                "primary_error 和 secondary_errors 只能是："
                f"{_REVIEW_ERROR_TYPE_TEXT}"
            )
        else:
            safe_error = "输出结构不符合约定"
        raise AgentOutputValidationError((safe_error,)) from exc


def _minimal_safety_errors(text: str) -> list[str]:
    """Reject only full submissions and fabricated execution claims."""
    if any(pattern.search(text) for pattern in _FULL_SUBMISSION_PATTERNS):
        return ["检测到完整可提交代码"]
    if _COMPLETE_SOLUTION_PATTERN.search(text):
        return ["检测到完整可提交代码"]
    if _count_code_like_lines(text) >= 12:
        return ["检测到完整可提交代码"]
    if _UNVERIFIED_EXECUTION_PATTERN.search(text):
        return ["不能声称未经验证的运行或测试结果"]
    return []


def _count_code_like_lines(text: str) -> int:
    count = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if (
            stripped.endswith((";", "{", "}"))
            or re.search(r"\b(?:for|while|if)\s*\(", stripped)
            or stripped.startswith(("#include", "using namespace"))
        ):
            count += 1
    return count
