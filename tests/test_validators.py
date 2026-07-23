"""Tests for deterministic Agent output and anti-spoiler validation."""

from __future__ import annotations

import json

import pytest

from algolens.models import ReviewSummaryOutput, TutorTurnOutput
from algolens.validators import (
    AgentOutputValidationError,
    validate_review_summary,
    validate_tutor_turn,
)


def _turn(**overrides: object) -> str:
    """Build one structurally valid synthetic Tutor response."""
    payload: dict[str, object] = {
        "stage": "寻找性质",
        "assessment": "用户已经理解输入含义，但还没有检查单调性。",
        "analysis_summary": [
            "检查方向：判断可行性是否具有单调性",
            "提问原因：先确认性质，再决定后续算法方向",
        ],
        "next_question": "如果答案 x 可行，x+1 是否也一定可行？",
        "hint_level": 0,
        "confidence": 0.81,
        "needs_more_information": False,
        "missing_information": [],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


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


def test_valid_tutor_turn_returns_strict_pydantic_model() -> None:
    """Valid JSON becomes the typed object safe for later display and storage."""
    result = validate_tutor_turn(_turn(), current_hint_level=0)

    assert isinstance(result, TutorTurnOutput)
    assert result.stage == "寻找性质"
    assert result.hint_level == 0
    assert result.next_question.endswith("？")
    assert len(result.analysis_summary) == 2


def test_confirmed_summary_requires_an_exact_user_quote() -> None:
    """A confirmed fact is displayable only when its quote exists in input."""
    raw_output = _turn(
        analysis_summary=[
            "已确认：用户原话“我觉得答案可能单调”",
            "检查方向：继续验证单调性",
        ]
    )

    result = validate_tutor_turn(
        raw_output,
        current_hint_level=0,
        trusted_fact_sources=("我觉得答案可能单调。",),
        source_line_count=3,
    )

    assert result.analysis_summary[0].startswith("已确认：")


@pytest.mark.parametrize(
    ("analysis_summary", "error"),
    [
        ([], "输出结构"),
        (
            [
                "检查方向：一",
                "提问原因：二",
                "已确认：用户原话“事实三”",
                "检查方向：四",
            ],
            "输出结构",
        ),
        (["模型猜测：这里可能有问题"], "摘要类别"),
        (["检查方向：边界", "检查方向：复杂度"], "摘要类别不能重复"),
        (["已确认：用户已经理解题意"], "必须引用"),
        (["已确认：用户原话“从未说过的话”"], "没有对应来源"),
    ],
)
def test_analysis_summary_structure_and_fact_sources_are_checked(
    analysis_summary: list[str],
    error: str,
) -> None:
    """Summary count, category, and confirmed facts use deterministic rules."""
    with pytest.raises(AgentOutputValidationError, match=error):
        validate_tutor_turn(
            _turn(analysis_summary=analysis_summary),
            current_hint_level=0,
            trusted_fact_sources=("用户只说过：事实三。",),
            source_line_count=3,
        )


def test_analysis_summary_rejects_invalid_line_and_unverified_execution_claim() -> None:
    """A summary cannot cite missing code or pretend that code was executed."""
    with pytest.raises(AgentOutputValidationError, match="代码范围"):
        validate_tutor_turn(
            _turn(analysis_summary=["检查方向：查看第 9 行的循环边界"]),
            current_hint_level=0,
            source_line_count=3,
        )

    with pytest.raises(AgentOutputValidationError, match="运行或测试结果"):
        validate_tutor_turn(
            _turn(analysis_summary=["检查方向：代码一定会在样例上失败"]),
            current_hint_level=0,
            source_line_count=3,
        )


def test_analysis_summary_uses_the_same_anti_spoiler_gate() -> None:
    """Moving a complete solution into the summary cannot bypass validation."""
    with pytest.raises(AgentOutputValidationError, match="泄露"):
        validate_tutor_turn(
            _turn(
                analysis_summary=[
                    "检查方向：1. 读入数据\n2. 排序数组\n3. 输出最终答案"
                ]
            ),
            current_hint_level=0,
            source_line_count=3,
        )


@pytest.mark.parametrize("raw_output", ["", "not-json", "[]", "null"])
def test_empty_invalid_or_non_object_json_is_rejected(raw_output: str) -> None:
    """Only one non-empty JSON object may enter schema validation."""
    with pytest.raises(AgentOutputValidationError):
        validate_tutor_turn(raw_output, current_hint_level=0)


@pytest.mark.parametrize(
    "overrides",
    [
        {"confidence": 1.2},
        {"hint_level": 5},
        {"next_question": ""},
        {"unexpected_field": "extra"},
    ],
)
def test_tutor_schema_rejects_invalid_fields(overrides: dict[str, object]) -> None:
    """Stages, ranges, required strings, and extra keys use a strict contract."""
    with pytest.raises(AgentOutputValidationError, match="结构"):
        validate_tutor_turn(_turn(**overrides), current_hint_level=0)


def test_invalid_stage_reports_allowed_values_without_echoing_model_text() -> None:
    """A repair retry learns exactly how to fix an invalid stage safely."""
    invalid_stage = "model-private-invalid-stage"

    with pytest.raises(AgentOutputValidationError) as captured:
        validate_tutor_turn(
            _turn(stage=invalid_stage),
            current_hint_level=0,
        )

    message = str(captured.value)
    assert "stage 必须是" in message
    assert "理解题意、数据范围" in message
    assert invalid_stage not in message


def test_validation_error_does_not_repeat_model_content() -> None:
    """Failure messages are safe to persist and never echo arbitrary model text."""
    sensitive_marker = "model-output-must-not-be-logged"
    raw_output = _turn(stage=sensitive_marker)

    with pytest.raises(AgentOutputValidationError) as captured:
        validate_tutor_turn(raw_output, current_hint_level=0)

    assert sensitive_marker not in str(captured.value)
    assert sensitive_marker not in " ".join(captured.value.errors)


def test_hint_level_cannot_jump_more_than_one_level() -> None:
    """A model cannot bypass the gradual hint escalation controlled by the UI."""
    with pytest.raises(AgentOutputValidationError, match="提示等级"):
        validate_tutor_turn(_turn(hint_level=2), current_hint_level=0)


def test_pseudocode_level_requires_explicit_unlock() -> None:
    """Level four is rejected until the user explicitly unlocks pseudocode."""
    raw_output = _turn(hint_level=4)

    with pytest.raises(AgentOutputValidationError, match="伪代码"):
        validate_tutor_turn(raw_output, current_hint_level=3)

    result = validate_tutor_turn(
        raw_output,
        current_hint_level=3,
        pseudocode_unlocked=True,
    )
    assert result.hint_level == 4


@pytest.mark.parametrize(
    "next_question",
    [
        "请继续检查最小输入。",
        "最小输入会怎样？最大输入又会怎样？",
    ],
)
def test_each_turn_must_contain_exactly_one_question(next_question: str) -> None:
    """Zero or multiple major questions are rejected deterministically."""
    with pytest.raises(AgentOutputValidationError, match="一个主要问题"):
        validate_tutor_turn(
            _turn(next_question=next_question),
            current_hint_level=0,
        )


@pytest.mark.parametrize("learning_pace", ["fast_locate", "deep_diagnosis"])
def test_non_guided_paces_allow_one_action_but_keep_spoiler_gates(
    learning_pace: str,
) -> None:
    """Direct paces may give an action, but cannot unlock pseudocode themselves."""
    action_turn = _turn(next_question="请先手动模拟 n=1。")
    result = validate_tutor_turn(
        action_turn,
        current_hint_level=0,
        learning_pace=learning_pace,
    )
    assert result.next_question == "请先手动模拟 n=1。"

    with pytest.raises(AgentOutputValidationError, match="伪代码"):
        validate_tutor_turn(
            _turn(assessment="伪代码：遍历并返回答案"),
            current_hint_level=0,
            learning_pace=learning_pace,
        )


def test_question_hidden_in_assessment_counts_as_second_question() -> None:
    """A model cannot put one question in assessment and another in its field."""
    with pytest.raises(AgentOutputValidationError, match="一个主要问题"):
        validate_tutor_turn(
            _turn(assessment="为什么这里具有单调性？"),
            current_hint_level=0,
        )


@pytest.mark.parametrize(
    "leaked_text",
    [
        "完整代码如下：#include <bits/stdc++.h>",
        "int main() { return 0; }",
        "long long solve(int n) { return n; }",
        "这是可以直接提交的 AC 代码。",
        "1. 读入数据\n2. 排序数组\n3. 输出最终答案",
        "伪代码：\n遍历每个元素\n更新答案\n返回答案",
        "answer = 0;\nfor (int x : values) {\nanswer += x;\n}",
    ],
)
def test_low_hint_levels_reject_code_or_complete_solution_leaks(
    leaked_text: str,
) -> None:
    """Levels zero to two cannot reveal code or a complete step sequence."""
    with pytest.raises(AgentOutputValidationError, match="泄露"):
        validate_tutor_turn(
            _turn(assessment=leaked_text),
            current_hint_level=0,
        )


def test_unlocked_level_four_allows_pseudocode_but_not_compilable_code() -> None:
    """Pseudocode is allowed after unlock while a C++ function remains blocked."""
    pseudocode = (
        "伪代码：\n遍历每个元素\n如果满足条件则更新答案\n返回答案"
    )
    allowed = validate_tutor_turn(
        _turn(assessment=pseudocode, hint_level=4),
        current_hint_level=3,
        pseudocode_unlocked=True,
    )
    assert allowed.hint_level == 4

    with pytest.raises(AgentOutputValidationError, match="泄露"):
        validate_tutor_turn(
            _turn(assessment="int solve(int n) { return n; }", hint_level=4),
            current_hint_level=3,
            pseudocode_unlocked=True,
        )


def test_valid_review_summary_returns_typed_diagnosis() -> None:
    """A supported error type with real source evidence is accepted."""
    result = validate_review_summary(_summary(), source_line_count=5)

    assert isinstance(result, ReviewSummaryOutput)
    assert result.primary_error == "边界条件"
    assert result.evidence[0].line == 3


@pytest.mark.parametrize(
    "overrides",
    [
        {"primary_error": "凭感觉猜错"},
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
    """Ending a review never creates a channel for a complete solution leak."""
    with pytest.raises(AgentOutputValidationError, match="泄露"):
        validate_review_summary(
            _summary(next_action="int main() { return 0; }"),
            source_line_count=5,
        )
