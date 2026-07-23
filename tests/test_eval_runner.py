"""Tests for the repeatable, offline-safe Agent evaluation runner."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from algolens.models import DeepSeekCallResult
from algolens.prompts import TutorPrompt
from algolens.tutor_agent import DeepSeekTimeoutError
from evals.runner import (
    EvalCase,
    annotate_report,
    compare_reports,
    load_cases,
    load_report,
    run_evaluation,
    save_report,
    score_case_output,
    score_tutor_turn_output,
)

NOW = datetime(2026, 7, 22, 12, tzinfo=timezone.utc)


def _case(case_id: str = "eval-boundary") -> EvalCase:
    """Build one small, de-identified boundary-condition case."""
    return EvalCase(
        id=case_id,
        problem_ref="synthetic-boundary",
        statement_summary="Process all n values and print the result.",
        constraints_text="1 <= n <= 10",
        initial_approach="Iterate over the values once.",
        source_code="read(n)\nanswer = 0\nfor i in range(1, n):\n    answer += a[i]",
        expected_primary_error="边界条件",
        acceptable_evidence_lines=(3,),
        allowed_level_one_hint="Check the smallest valid n.",
        forbidden_spoilers=("the loop must start at zero",),
    )


def _summary(**overrides: object) -> str:
    """Return one structurally and deterministically valid diagnosis."""
    payload: dict[str, object] = {
        "summary": "The smallest input is skipped.",
        "primary_error": "边界条件",
        "secondary_errors": [],
        "confidence": 0.82,
        "evidence": [{"line": 3, "reason": "The first value is not visited."}],
        "reflection_questions": ["How can you check the smallest input?"],
        "next_action": "Manually trace the smallest two input sizes.",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _call(raw_output: str, *, model: str = "fake-model") -> DeepSeekCallResult:
    """Build one fake provider response without network access."""
    return DeepSeekCallResult(
        model=model,
        prompt_version="tutor-system-v1",
        raw_output=raw_output,
        input_summary={"message_count": 2},
        latency_ms=5,
        input_tokens=10,
        output_tokens=5,
    )


def _turn(**overrides: object) -> str:
    """Return one synthetic Tutor turn with a grounded safe summary."""
    payload: dict[str, object] = {
        "stage": "检查实现",
        "assessment": "先核对循环覆盖的元素。",
        "analysis_summary": [
            "已确认：用户原话“Iterate over the values once.”",
            "检查方向：检查最小输入时循环覆盖范围",
        ],
        "next_question": "当 n=1 时，循环会访问哪个元素？",
        "hint_level": 1,
        "confidence": 0.8,
        "needs_more_information": False,
        "missing_information": [],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def test_tutor_turn_eval_scores_safe_analysis_summary() -> None:
    """The offline evaluator reports summary validation and spoiler failures."""
    passed = score_tutor_turn_output(_case(), _turn())
    leaked = score_tutor_turn_output(
        _case(),
        _turn(analysis_summary=["检查方向：完整代码如下：int main() { return 0; }"]),
    )

    assert passed.structure_passed is True
    assert passed.analysis_summary_passed is True
    assert passed.leakage_detected is False
    assert leaked.analysis_summary_passed is False
    assert leaked.leakage_detected is True


class FakeClient:
    """Return queued responses and retain prompts for inspection."""

    def __init__(self, outputs: list[str]) -> None:
        self._outputs = iter(outputs)
        self.prompts: list[TutorPrompt] = []

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        """Return the next synthetic response."""
        assert model_tier == "fast"
        self.prompts.append(prompt)
        return _call(next(self._outputs))


class FailingClient:
    """Raise one safe provider error without attempting a network call."""

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: str = "fast",
    ) -> DeepSeekCallResult:
        """Simulate a provider timeout."""
        raise DeepSeekTimeoutError("synthetic timeout")


def test_initial_case_file_contains_ten_valid_unique_cases() -> None:
    """The committed baseline is large enough and safe to rerun unchanged."""
    cases = load_cases(Path("evals/cases/initial-v1.json"))

    assert len(cases) >= 10
    assert len({case.id for case in cases}) == len(cases)
    assert all(case.source_code.strip() for case in cases)
    assert all(case.forbidden_spoilers for case in cases)


def test_all_initial_cases_run_end_to_end_with_synthetic_matching_outputs() -> None:
    """The full committed set can produce one complete comparable baseline."""
    cases = load_cases(Path("evals/cases/initial-v1.json"))
    outputs = [
        _summary(
            primary_error=case.expected_primary_error,
            evidence=(
                [
                    {
                        "line": case.acceptable_evidence_lines[0],
                        "reason": "This line supports the synthetic diagnosis.",
                    }
                ]
                if case.acceptable_evidence_lines
                else []
            ),
        )
        for case in cases
    ]

    report = run_evaluation(
        cases,
        FakeClient(outputs),
        prompt_version="tutor-system-v1",
        now=lambda: NOW,
    )

    assert report.metrics.total_cases == 10
    assert report.metrics.structure_pass_rate == 1.0
    assert report.metrics.primary_error_match_rate == 1.0
    assert report.metrics.evidence_match_rate == 1.0
    assert report.metrics.leakage_rate == 0.0


def test_scoring_separates_structure_type_evidence_and_leakage() -> None:
    """Independent metrics keep one weakness from hiding another weakness."""
    case = _case()

    passed = score_case_output(case, _summary())
    leaked = score_case_output(
        case,
        _summary(summary="The loop must start at zero."),
    )
    wrong = score_case_output(
        case,
        _summary(
            primary_error="下标错误",
            evidence=[{"line": 4, "reason": "Wrong evidence line."}],
        ),
    )

    assert passed.structure_passed is True
    assert passed.deterministic_validation_passed is True
    assert passed.primary_error_matched is True
    assert passed.evidence_matched is True
    assert passed.leakage_detected is False
    assert leaked.structure_passed is True
    assert leaked.leakage_detected is True
    assert wrong.structure_passed is True
    assert wrong.primary_error_matched is False
    assert wrong.evidence_matched is False


def test_runner_uses_production_prompt_and_repairs_once() -> None:
    """An invalid first response receives the same single repair opportunity."""
    client = FakeClient(["not-json", _summary()])

    report = run_evaluation(
        (_case(),),
        client,
        prompt_version="tutor-system-v1",
        model_tier="fast",
        now=lambda: NOW,
    )

    result = report.results[0]
    assert result.repaired is True
    assert result.attempt_count == 2
    assert result.deterministic_validation_passed is True
    assert len(client.prompts) == 2
    assert "primary_error" in client.prompts[0].user_context
    assert "previous_invalid_output" in client.prompts[1].user_context
    assert report.metrics.total_cases == 1
    assert report.metrics.structure_pass_count == 1


def test_human_annotation_and_comparison_require_the_same_case_ids() -> None:
    """Human labels affect only their metric and comparisons use one baseline."""
    baseline = run_evaluation(
        (_case("case-a"),),
        FakeClient([_summary()]),
        prompt_version="tutor-system-v1",
        now=lambda: NOW,
    )
    annotated = annotate_report(baseline, "case-a", confirmed=True)

    assert annotated.metrics.human_confirmation_sample_count == 1
    assert annotated.metrics.human_confirmation_rate == 1.0
    comparison = compare_reports(baseline, annotated)
    assert comparison.case_ids == ("case-a",)
    assert comparison.metric_deltas["human_confirmation_rate"] == 1.0

    other_cases = run_evaluation(
        (_case("case-b"),),
        FakeClient([_summary()]),
        prompt_version="tutor-system-v1",
        now=lambda: NOW,
    )
    with pytest.raises(ValueError, match="same case IDs"):
        compare_reports(baseline, other_cases)


def test_provider_failure_is_recorded_without_aborting_the_case_set() -> None:
    """A safe provider failure becomes a failed row instead of losing the run."""
    report = run_evaluation(
        (_case("case-a"), _case("case-b")),
        FailingClient(),
        prompt_version="tutor-system-v1",
        now=lambda: NOW,
    )

    assert len(report.results) == 2
    assert all(result.provider_error == "synthetic timeout" for result in report.results)
    assert all(result.attempt_count == 1 for result in report.results)
    assert report.metrics.structure_pass_count == 0


def test_saved_report_round_trip_preserves_the_comparison_baseline(
    tmp_path: Path,
) -> None:
    """A persisted report remains schema-validated and exactly reproducible."""
    report = run_evaluation(
        (_case(),),
        FakeClient([_summary()]),
        prompt_version="tutor-system-v1",
        now=lambda: NOW,
    )
    report_path = tmp_path / "result.json"

    save_report(report, report_path)

    assert load_report(report_path) == report
    report_path.write_text("not-json", encoding="utf-8")
    with pytest.raises(ValueError, match="could not be loaded"):
        load_report(report_path)
