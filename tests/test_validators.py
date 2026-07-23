"""Tests for minimal Tutor safety and structured final-diagnosis validation."""

from __future__ import annotations

import json

import pytest

from algolens.models import ReviewSummaryOutput, TutorTurnOutput
from algolens.validators import (
    AgentOutputValidationError,
    validate_review_summary,
    validate_tutor_turn,
)


def _turn(response: object = "先看两个方向：边界是否正确？复杂度是否足够？") -> str:
    """Build one minimal autonomous Tutor response."""
    return json.dumps({"response": response}, ensure_ascii=False)


def _summary(**overrides: object) -> str:
    """Build one structurally valid synthetic end-of-review response."""
    payload: dict[str, object] = {
        "summary": "整体方向正确，主要遗漏了最小输入。",
        "primary_error": "边界条件",
        "secondary_errors": [],
        "confidence": 0.82,
        "evidence": [{"line": 3, "reason": "最小输入时主体逻辑不执行"}],
        "reflection_questions": ["提交前可以怎样检查最小输入？"],
        "next_action": "手动模拟最小输入和相邻规模。",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def test_valid_tutor_turn_keeps_autonomous_response() -> None:
    """Multiple questions and a freely organized explanation are accepted."""
    result = validate_tutor_turn(_turn())

    assert isinstance(result, TutorTurnOutput)
    assert result.response.count("？") == 2


def test_tutor_turn_allows_pseudocode_steps_and_short_code() -> None:
    """Useful coaching detail is no longer blocked by hint-framework regexes."""
    response = (
        "可以分三步检查：\n"
        "1. 手算最小输入\n"
        "2. 检查循环边界\n"
        "3. 比较复杂度\n"
        "伪代码：遍历元素并维护答案。\n"
        "短片段可以写成 `answer += value;`。"
    )

    assert validate_tutor_turn(_turn(response)).response == response


def test_legacy_tutor_envelope_is_read_without_old_constraints() -> None:
    """Saved v1-v3 messages remain readable after the contract is simplified."""
    raw_output = json.dumps(
        {
            "stage": "寻找性质",
            "assessment": "先检查当前思路。",
            "analysis_summary": ["旧版摘要格式不再参与校验"],
            "next_question": "边界怎样？复杂度怎样？",
            "hint_level": 4,
            "confidence": 0.8,
            "needs_more_information": False,
            "missing_information": [],
        },
        ensure_ascii=False,
    )

    result = validate_tutor_turn(raw_output)

    assert result.response == "先检查当前思路。\n\n边界怎样？复杂度怎样？"


@pytest.mark.parametrize("raw_output", ["", "not-json", "[]", "null"])
def test_empty_invalid_or_non_object_json_is_rejected(raw_output: str) -> None:
    """The transport envelope must remain a non-empty JSON object."""
    with pytest.raises(AgentOutputValidationError):
        validate_tutor_turn(raw_output)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"response": ""},
        {"response": 42},
    ],
)
def test_tutor_response_field_is_required(payload: dict[str, object]) -> None:
    """Only the single displayable response field is required."""
    with pytest.raises(AgentOutputValidationError, match="结构"):
        validate_tutor_turn(json.dumps(payload, ensure_ascii=False))


def test_extra_metadata_does_not_restrict_the_reply() -> None:
    """Provider-added metadata is ignored instead of rejecting useful text."""
    raw_output = json.dumps(
        {"response": "先检查边界。", "provider_note": "optional"},
        ensure_ascii=False,
    )

    assert validate_tutor_turn(raw_output).response == "先检查边界。"


@pytest.mark.parametrize(
    "response",
    [
        "完整代码如下：#include <bits/stdc++.h>",
        "int main() { return 0; }",
        "这是可直接提交的代码。",
    ],
)
def test_full_submission_code_is_rejected(response: str) -> None:
    """The remaining spoiler boundary only blocks submission-ready answers."""
    with pytest.raises(AgentOutputValidationError, match="完整可提交代码"):
        validate_tutor_turn(_turn(response))


def test_unverified_execution_claim_is_rejected() -> None:
    """The Tutor cannot pretend that local user code was actually executed."""
    with pytest.raises(AgentOutputValidationError, match="未经验证"):
        validate_tutor_turn(_turn("这段代码已经在样例上失败。"))


def test_validation_error_does_not_echo_model_content() -> None:
    """Failure messages remain safe to persist in local traces."""
    sensitive_marker = "model-output-must-not-be-logged"
    raw_output = json.dumps(
        {"response": 1, "private": sensitive_marker},
        ensure_ascii=False,
    )

    with pytest.raises(AgentOutputValidationError) as captured:
        validate_tutor_turn(raw_output)

    assert sensitive_marker not in str(captured.value)
    assert sensitive_marker not in " ".join(captured.value.errors)


def test_valid_review_summary_returns_typed_diagnosis() -> None:
    """A supported error type with real source evidence is accepted."""
    result = validate_review_summary(_summary(), source_line_count=5)

    assert isinstance(result, ReviewSummaryOutput)
    assert result.primary_error == "边界条件"
    assert result.evidence[0].line == 3


def test_review_summary_normalizes_common_reading_error_alias() -> None:
    """DeepSeek's natural synonym maps to the persisted product enum."""
    result = validate_review_summary(
        _summary(
            primary_error="题目理解错误",
            secondary_errors=["算法设计错误"],
        ),
        source_line_count=5,
    )

    assert result.primary_error == "读题错误"
    assert result.secondary_errors == ("算法选择错误",)


def test_unknown_review_error_reports_the_allowed_enum() -> None:
    """The repair retry receives an actionable error instead of a generic shape error."""
    with pytest.raises(AgentOutputValidationError) as captured:
        validate_review_summary(
            _summary(primary_error="凭感觉猜错"),
            source_line_count=5,
        )

    assert "primary_error 和 secondary_errors 只能是" in str(captured.value)
    assert "读题错误" in str(captured.value)
    assert "信息不足" in str(captured.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"secondary_errors": ["下标错误", "初始化错误", "整型溢出"]},
        {"confidence": -0.1},
    ],
)
def test_review_summary_uses_fixed_error_contract(
    overrides: dict[str, object],
) -> None:
    """Unknown errors, too many secondary errors, and invalid confidence fail."""
    with pytest.raises(AgentOutputValidationError, match="结构"):
        validate_review_summary(_summary(**overrides), source_line_count=5)


@pytest.mark.parametrize("line", [0, 6, 999])
def test_evidence_line_must_exist_in_source(line: int) -> None:
    """Evidence cannot cite line zero or lines beyond the user's source code."""
    with pytest.raises(AgentOutputValidationError, match="证据行号"):
        validate_review_summary(
            _summary(evidence=[{"line": line, "reason": "synthetic reason"}]),
            source_line_count=5,
        )


def test_non_information_error_requires_evidence() -> None:
    """A concrete diagnosis without source evidence cannot become a candidate."""
    with pytest.raises(AgentOutputValidationError, match="证据"):
        validate_review_summary(_summary(evidence=[]), source_line_count=5)

    result = validate_review_summary(
        _summary(
            primary_error="信息不足",
            evidence=[],
            summary="当前资料不足，无法形成可靠诊断。",
        ),
        source_line_count=5,
    )
    assert result.primary_error == "信息不足"


def test_review_summary_also_rejects_complete_code() -> None:
    """Ending a review never creates a channel for a full submission."""
    with pytest.raises(AgentOutputValidationError, match="完整可提交代码"):
        validate_review_summary(
            _summary(next_action="int main() { return 0; }"),
            source_line_count=5,
        )
