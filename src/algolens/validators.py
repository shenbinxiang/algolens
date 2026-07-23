"""Deterministic validation for model outputs and anti-spoiler rules."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import TypeVar, get_args

from pydantic import BaseModel, ValidationError

from algolens.models import (
    LearningPace,
    ReviewMessage,
    ReviewSession,
    ReviewSummaryOutput,
    TutorStage,
    TutorTurnOutput,
)

_OutputModel = TypeVar("_OutputModel", bound=BaseModel)

_COMPLETE_CODE_PATTERNS = (
    re.compile(r"#\s*include\s*[<\"]", re.IGNORECASE),
    re.compile(r"\busing\s+namespace\s+std\b", re.IGNORECASE),
    re.compile(
        r"\b(?:int|void|bool|double|float|auto|signed|string|long\s+long)"
        r"\s+\w+\s*\([^)]*\)\s*\{",
        re.IGNORECASE,
    ),
)
_COMPLETE_SOLUTION_PATTERN = re.compile(
    r"完整(?:正确)?(?:代码|解法)|直接提交|AC\s*代码|最终答案如下",
    re.IGNORECASE,
)
_PSEUDOCODE_PATTERN = re.compile(r"(?:伪代码|pseudocode)\s*[:：]", re.IGNORECASE)
_NUMBERED_STEP_PATTERN = re.compile(
    r"(?m)^\s*(?:\d+[.)、]|步骤\s*[一二三四五六七八九十\d]+)"
)
_SUMMARY_PREFIX_PATTERN = re.compile(r"^(已确认|检查方向|提问原因)：(.+)$", re.DOTALL)
_FACT_QUOTE_PATTERN = re.compile(r"“([^”]{2,200})”|\"([^\"]{2,200})\"")
_LINE_REFERENCE_PATTERN = re.compile(r"第\s*(\d+)\s*行")
_UNVERIFIED_EXECUTION_PATTERN = re.compile(
    r"(?:代码|测试|样例).{0,18}(?:一定|必然|确认|已经|已).{0,8}"
    r"(?:失败|通过|出错)",
    re.IGNORECASE,
)
_TUTOR_STAGE_ERROR = "stage 必须是：" + "、".join(get_args(TutorStage))


class AgentOutputValidationError(ValueError):
    """A safe collection of deterministic errors without raw model content."""

    def __init__(self, errors: Sequence[str]) -> None:
        safe_errors = tuple(errors) or ("输出校验失败",)
        self.errors = safe_errors
        super().__init__("Agent 输出校验失败：" + "；".join(safe_errors))


def validate_tutor_turn(
    raw_output: str,
    *,
    current_hint_level: int,
    hint_increase_limit: int = 1,
    pseudocode_unlocked: bool = False,
    trusted_fact_sources: Sequence[str] = (),
    source_line_count: int | None = None,
    learning_pace: LearningPace = "guided",
) -> TutorTurnOutput:
    """Validate one JSON Tutor turn before it can be displayed or persisted."""
    if not 0 <= current_hint_level <= 4:
        raise ValueError("current_hint_level must be between 0 and 4")
    if hint_increase_limit not in {0, 1}:
        raise ValueError("hint_increase_limit must be zero or one")
    if source_line_count is not None and source_line_count <= 0:
        raise ValueError("source_line_count must be positive")
    if learning_pace not in {"guided", "fast_locate", "deep_diagnosis"}:
        raise ValueError("learning_pace is invalid")
    output = _parse_output(raw_output, TutorTurnOutput)
    errors: list[str] = []

    if output.hint_level > current_hint_level + hint_increase_limit:
        errors.append("提示等级不能一次提升超过一级")
    if (
        output.hint_level == 4
        and current_hint_level < 4
        and not pseudocode_unlocked
    ):
        errors.append("伪代码提示等级必须由用户明确解锁")

    question_count = _count_questions(
        (
            output.assessment,
            *output.analysis_summary,
            output.next_question,
            *output.missing_information,
        )
    )
    if learning_pace == "guided" and question_count != 1:
        errors.append("每轮必须且只能包含一个主要问题")
    if learning_pace != "guided" and question_count > 1:
        errors.append("每轮最多包含一个主要问题")

    if output.needs_more_information and not output.missing_information:
        errors.append("需要更多信息时必须列出缺失项")
    if not output.needs_more_information and output.missing_information:
        errors.append("信息充足时 missing_information 必须为空")
    if any(not item.strip() for item in output.missing_information):
        errors.append("缺失信息描述不能为空")

    try:
        validate_analysis_summary(
            output.analysis_summary,
            trusted_fact_sources=trusted_fact_sources,
            source_line_count=source_line_count,
            hint_level=output.hint_level,
        )
    except AgentOutputValidationError as summary_error:
        errors.extend(summary_error.errors)

    errors.extend(
        _anti_spoiler_errors(
            "\n".join(
                (
                    output.assessment,
                    output.next_question,
                    *output.missing_information,
                )
            ),
            hint_level=output.hint_level,
        )
    )
    if errors:
        raise AgentOutputValidationError(errors)
    return output


def validate_analysis_summary(
    summaries: Sequence[str],
    *,
    trusted_fact_sources: Sequence[str],
    source_line_count: int | None,
    hint_level: int,
) -> tuple[str, ...]:
    """Validate a displayable summary against sources and spoiler limits."""
    if not 0 <= hint_level <= 4:
        raise ValueError("hint_level must be between 0 and 4")
    if source_line_count is not None and source_line_count <= 0:
        raise ValueError("source_line_count must be positive")
    summary_tuple = tuple(summaries)
    errors = _analysis_summary_errors(
        summary_tuple,
        trusted_fact_sources=trusted_fact_sources,
        source_line_count=source_line_count,
    )
    errors.extend(
        _anti_spoiler_errors(
            "\n".join(_summary_content(item) for item in summary_tuple),
            hint_level=hint_level,
        )
    )
    if errors:
        raise AgentOutputValidationError(errors)
    return summary_tuple


def review_fact_sources(
    session: ReviewSession,
    messages: Sequence[ReviewMessage],
) -> tuple[str, ...]:
    """Collect user-provided text that a confirmed summary may quote."""
    session_sources = (
        session.problem_ref,
        session.statement_text,
        session.constraints_text,
        session.source_code,
        session.initial_approach,
        session.verdict or "",
    )
    user_messages = tuple(
        message.content for message in messages if message.role == "user"
    )
    return tuple(source for source in (*session_sources, *user_messages) if source)


def _analysis_summary_errors(
    summaries: Sequence[str],
    *,
    trusted_fact_sources: Sequence[str],
    source_line_count: int | None,
) -> list[str]:
    """Return safe errors for summary categories and traceable fact claims."""
    errors: list[str] = []
    categories: list[str] = []
    normalized_sources = tuple(
        _normalize_fact_text(source)
        for source in trusted_fact_sources
        if isinstance(source, str) and source.strip()
    )

    for summary in summaries:
        match = _SUMMARY_PREFIX_PATTERN.fullmatch(summary)
        if match is None:
            errors.append(
                "分析摘要类别必须是已确认、检查方向或提问原因"
            )
            continue
        category, content = match.groups()
        categories.append(category)

        if category == "已确认":
            quotes = tuple(
                first or second
                for first, second in _FACT_QUOTE_PATTERN.findall(content)
            )
            if not quotes:
                errors.append("已确认信息必须引用用户输入中的原文")
            elif any(
                not any(
                    _normalize_fact_text(quote) in source
                    for source in normalized_sources
                )
                for quote in quotes
            ):
                errors.append("已确认信息引用的原文没有对应来源")

        line_numbers = tuple(
            int(value) for value in _LINE_REFERENCE_PATTERN.findall(content)
        )
        if line_numbers and (
            source_line_count is None
            or any(line > source_line_count for line in line_numbers)
        ):
            errors.append("分析摘要引用的行号超出用户代码范围")

        if _UNVERIFIED_EXECUTION_PATTERN.search(content):
            errors.append("分析摘要不能声称未经验证的运行或测试结果")

    if len(set(categories)) != len(categories):
        errors.append("分析摘要类别不能重复")
    return errors


def _normalize_fact_text(value: str) -> str:
    """Normalize spacing and case before exact-source containment checks."""
    return re.sub(r"\s+", "", value).casefold()


def _summary_content(summary: str) -> str:
    """Remove the safe category prefix before applying spoiler heuristics."""
    match = _SUMMARY_PREFIX_PATTERN.fullmatch(summary)
    return match.group(2) if match is not None else summary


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
        _anti_spoiler_errors(
            "\n".join(
                (
                    output.summary,
                    *(item.reason for item in output.evidence),
                    *output.reflection_questions,
                    output.next_action,
                )
            ),
            hint_level=4,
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
            item["loc"] == ("stage",) and item["type"] == "literal_error"
            for item in errors
        ):
            safe_error = _TUTOR_STAGE_ERROR
        elif any(
            "evidence" in item["loc"] and "line" in item["loc"]
            for item in errors
        ):
            safe_error = "证据行号必须是正整数"
        else:
            safe_error = "输出结构不符合约定"
        raise AgentOutputValidationError((safe_error,)) from exc


def _count_questions(values: Sequence[str]) -> int:
    return sum(value.count("?") + value.count("？") for value in values)


def _anti_spoiler_errors(text: str, *, hint_level: int) -> list[str]:
    if any(pattern.search(text) for pattern in _COMPLETE_CODE_PATTERNS):
        return ["检测到大段代码或完整解法泄露"]
    if _COMPLETE_SOLUTION_PATTERN.search(text):
        return ["检测到大段代码或完整解法泄露"]
    if _count_code_like_lines(text) >= 4:
        return ["检测到大段代码或完整解法泄露"]
    if hint_level < 4 and _PSEUDOCODE_PATTERN.search(text):
        return ["检测到未解锁的伪代码或完整解法泄露"]
    if hint_level <= 2 and len(_NUMBERED_STEP_PATTERN.findall(text)) >= 3:
        return ["检测到大段代码或完整解法泄露"]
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
