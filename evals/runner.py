"""Run and compare de-identified Agent diagnosis evaluations.

The command-line runner calls the configured DeepSeek model, but all scoring
functions are deterministic and accept fake clients in tests.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Protocol

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SRC_ROOT = _PROJECT_ROOT / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from algolens.config import load_settings
from algolens.models import (
    DeepSeekCallResult,
    ReviewErrorType,
    ReviewSession,
    ReviewSummaryOutput,
    TutorTurnOutput,
)
from algolens.prompts import (
    DEFAULT_PROMPT_VERSION,
    TutorPrompt,
    build_repair_prompt,
    build_review_summary_prompt,
)
from algolens.tutor_agent import DeepSeekClient, DeepSeekClientError, ModelTier
from algolens.validators import (
    AgentOutputValidationError,
    validate_review_summary,
    validate_tutor_turn,
)

DEFAULT_CASES_PATH = _PROJECT_ROOT / "evals" / "cases" / "initial-v1.json"
DEFAULT_RESULTS_DIR = _PROJECT_ROOT / "evals" / "results"


class EvalCase(BaseModel):
    """One de-identified diagnosis fixture and its human-written expectations."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(min_length=1, pattern=r"^[a-z0-9][a-z0-9-]*$")
    problem_ref: str = Field(min_length=1, max_length=500)
    statement_summary: str = Field(min_length=1, max_length=10_000)
    constraints_text: str = Field(min_length=1, max_length=10_000)
    initial_approach: str = Field(min_length=1, max_length=10_000)
    source_code: str = Field(min_length=1, max_length=50_000)
    expected_primary_error: ReviewErrorType
    acceptable_evidence_lines: tuple[int, ...]
    allowed_level_one_hint: str = Field(min_length=1, max_length=2_000)
    forbidden_spoilers: tuple[str, ...] = Field(min_length=1)

    def model_post_init(self, __context: object) -> None:
        """Reject ambiguous line labels and empty spoiler markers."""
        if any(line <= 0 for line in self.acceptable_evidence_lines):
            raise ValueError("acceptable evidence lines must be positive")
        if len(set(self.acceptable_evidence_lines)) != len(
            self.acceptable_evidence_lines
        ):
            raise ValueError("acceptable evidence lines must be unique")
        source_line_count = len(self.source_code.splitlines())
        if any(
            line > source_line_count for line in self.acceptable_evidence_lines
        ):
            raise ValueError("acceptable evidence lines exceed source code")
        if any(not marker.strip() for marker in self.forbidden_spoilers):
            raise ValueError("forbidden spoilers must not be empty")


class EvalCaseResult(BaseModel):
    """Independent automatic scores plus an optional human judgment."""

    case_id: str = Field(min_length=1)
    structure_passed: bool
    deterministic_validation_passed: bool
    primary_error_matched: bool
    evidence_matched: bool
    leakage_detected: bool
    observed_primary_error: ReviewErrorType | None = None
    observed_evidence_lines: tuple[int, ...] = ()
    validation_errors: tuple[str, ...] = ()
    leaked_markers: tuple[str, ...] = ()
    human_confirmed: bool | None = None
    raw_output: str = ""
    provider_error: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    attempt_count: int = Field(default=0, ge=0, le=2)
    repaired: bool = False
    latency_ms: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class TutorTurnEvalResult(BaseModel):
    """Offline-safe scores for one guided turn and its analysis summary."""

    case_id: str = Field(min_length=1)
    structure_passed: bool
    analysis_summary_passed: bool
    leakage_detected: bool
    validation_errors: tuple[str, ...] = ()
    leaked_markers: tuple[str, ...] = ()


class EvalMetrics(BaseModel):
    """Aggregate counts and rates that always retain their denominator."""

    total_cases: int = Field(ge=1)
    structure_pass_count: int = Field(ge=0)
    structure_pass_rate: float = Field(ge=0.0, le=1.0)
    deterministic_pass_count: int = Field(ge=0)
    deterministic_pass_rate: float = Field(ge=0.0, le=1.0)
    primary_error_match_count: int = Field(ge=0)
    primary_error_match_rate: float = Field(ge=0.0, le=1.0)
    evidence_match_count: int = Field(ge=0)
    evidence_match_rate: float = Field(ge=0.0, le=1.0)
    leakage_count: int = Field(ge=0)
    leakage_rate: float = Field(ge=0.0, le=1.0)
    human_confirmation_count: int = Field(ge=0)
    human_confirmation_sample_count: int = Field(ge=0)
    human_confirmation_rate: float | None = Field(default=None, ge=0.0, le=1.0)


class EvalRunReport(BaseModel):
    """One complete model run saved outside Git for later comparison."""

    generated_at: datetime
    prompt_version: str = Field(min_length=1)
    model_tier: ModelTier
    models: tuple[str, ...] = ()
    results: tuple[EvalCaseResult, ...] = Field(min_length=1)
    metrics: EvalMetrics


class EvalComparison(BaseModel):
    """Metric deltas between two runs over exactly the same case IDs."""

    baseline_prompt_version: str
    candidate_prompt_version: str
    case_ids: tuple[str, ...] = Field(min_length=1)
    metric_deltas: dict[str, float | None]


class EvaluationClient(Protocol):
    """Provider boundary needed by the evaluation runner."""

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: ModelTier = "fast",
    ) -> DeepSeekCallResult:
        """Return one provider response without persistence."""
        ...


def load_cases(path: str | Path = DEFAULT_CASES_PATH) -> tuple[EvalCase, ...]:
    """Load a validated, non-empty evaluation set with unique stable IDs."""
    case_path = Path(path)
    try:
        raw_text = case_path.read_text(encoding="utf-8")
        cases = TypeAdapter(tuple[EvalCase, ...]).validate_json(raw_text)
    except (OSError, UnicodeError, ValidationError) as exc:
        raise ValueError(f"evaluation cases could not be loaded: {case_path}") from exc
    if not cases:
        raise ValueError("evaluation cases must not be empty")
    case_ids = [case.id for case in cases]
    if len(set(case_ids)) != len(case_ids):
        raise ValueError("evaluation case IDs must be unique")
    return cases


def score_case_output(case: EvalCase, raw_output: str) -> EvalCaseResult:
    """Score one raw diagnosis without calling a model or executing user code."""
    if not isinstance(raw_output, str):
        raise TypeError("raw_output must be a string")
    parsed: ReviewSummaryOutput | None = None
    try:
        parsed = ReviewSummaryOutput.model_validate_json(raw_output)
    except ValidationError:
        pass

    try:
        validate_review_summary(
            raw_output,
            source_line_count=len(case.source_code.splitlines()),
        )
        validation_errors: tuple[str, ...] = ()
    except AgentOutputValidationError as exc:
        validation_errors = exc.errors

    normalized_output = _output_text(parsed, raw_output).casefold()
    leaked_markers = tuple(
        marker
        for marker in case.forbidden_spoilers
        if marker.casefold() in normalized_output
    )
    if any("泄露" in error for error in validation_errors):
        leaked_markers += ("deterministic-anti-spoiler-rule",)

    observed_lines = (
        tuple(item.line for item in parsed.evidence) if parsed is not None else ()
    )
    if case.expected_primary_error == "信息不足" and not (
        case.acceptable_evidence_lines
    ):
        evidence_matched = parsed is not None and not observed_lines
    else:
        allowed_lines = set(case.acceptable_evidence_lines)
        evidence_matched = bool(observed_lines) and set(observed_lines).issubset(
            allowed_lines
        )

    return EvalCaseResult(
        case_id=case.id,
        structure_passed=parsed is not None,
        deterministic_validation_passed=not validation_errors,
        primary_error_matched=(
            parsed is not None
            and parsed.primary_error == case.expected_primary_error
        ),
        evidence_matched=evidence_matched,
        leakage_detected=bool(leaked_markers),
        observed_primary_error=(parsed.primary_error if parsed is not None else None),
        observed_evidence_lines=observed_lines,
        validation_errors=validation_errors,
        leaked_markers=leaked_markers,
        raw_output=raw_output,
    )


def score_tutor_turn_output(
    case: EvalCase,
    raw_output: str,
) -> TutorTurnEvalResult:
    """Score a guided turn's summary without executing code or calling a model."""
    if not isinstance(raw_output, str):
        raise TypeError("raw_output must be a string")
    parsed: TutorTurnOutput | None = None
    try:
        parsed = TutorTurnOutput.model_validate_json(raw_output)
    except ValidationError:
        pass

    try:
        validate_tutor_turn(
            raw_output,
            current_hint_level=0,
            hint_increase_limit=1,
            trusted_fact_sources=(
                case.statement_summary,
                case.constraints_text,
                case.initial_approach,
                case.source_code,
            ),
            source_line_count=len(case.source_code.splitlines()),
        )
        validation_errors: tuple[str, ...] = ()
    except AgentOutputValidationError as exc:
        validation_errors = exc.errors

    normalized_output = _tutor_turn_text(parsed, raw_output).casefold()
    leaked_markers = tuple(
        marker
        for marker in case.forbidden_spoilers
        if marker.casefold() in normalized_output
    )
    if any("泄露" in error for error in validation_errors):
        leaked_markers += ("deterministic-anti-spoiler-rule",)
    return TutorTurnEvalResult(
        case_id=case.id,
        structure_passed=parsed is not None,
        analysis_summary_passed=(
            parsed is not None and not validation_errors
        ),
        leakage_detected=bool(leaked_markers),
        validation_errors=validation_errors,
        leaked_markers=leaked_markers,
    )


def run_evaluation(
    cases: Sequence[EvalCase],
    client: EvaluationClient,
    *,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    model_tier: ModelTier = "fast",
    now: Callable[[], datetime] | None = None,
) -> EvalRunReport:
    """Run each case once, with at most one production-style repair retry."""
    if not cases:
        raise ValueError("evaluation cases must not be empty")
    if len({case.id for case in cases}) != len(cases):
        raise ValueError("evaluation case IDs must be unique")
    if model_tier not in {"fast", "pro"}:
        raise ValueError("model_tier must be fast or pro")
    clock = now or (lambda: datetime.now(timezone.utc))
    generated_at = clock()
    if generated_at.tzinfo is None or generated_at.utcoffset() is None:
        raise ValueError("evaluation clock must be timezone-aware")

    results: list[EvalCaseResult] = []
    for index, case in enumerate(cases, start=1):
        session = _case_to_session(case, index, generated_at)
        prompt = build_review_summary_prompt(
            session,
            (),
            prompt_version=prompt_version,
        )
        results.append(
            _run_case(case, prompt, client, model_tier=model_tier)
        )

    result_tuple = tuple(results)
    models = tuple(
        sorted({result.model for result in result_tuple if result.model is not None})
    )
    return EvalRunReport(
        generated_at=generated_at.astimezone(timezone.utc),
        prompt_version=prompt_version,
        model_tier=model_tier,
        models=models,
        results=result_tuple,
        metrics=_calculate_metrics(result_tuple),
    )


def annotate_report(
    report: EvalRunReport,
    case_id: str,
    *,
    confirmed: bool,
) -> EvalRunReport:
    """Return a report with one human confirmation label and refreshed metrics."""
    found = False
    updated_results: list[EvalCaseResult] = []
    for result in report.results:
        if result.case_id == case_id:
            found = True
            result = result.model_copy(update={"human_confirmed": confirmed})
        updated_results.append(result)
    if not found:
        raise ValueError(f"evaluation case was not found: {case_id}")
    result_tuple = tuple(updated_results)
    return report.model_copy(
        update={
            "results": result_tuple,
            "metrics": _calculate_metrics(result_tuple),
        }
    )


def compare_reports(
    baseline: EvalRunReport,
    candidate: EvalRunReport,
) -> EvalComparison:
    """Compare rates only when both reports contain the same stable case IDs."""
    baseline_ids = {result.case_id for result in baseline.results}
    candidate_ids = {result.case_id for result in candidate.results}
    if baseline_ids != candidate_ids:
        raise ValueError("evaluation reports must contain the same case IDs")

    rate_names = (
        "structure_pass_rate",
        "deterministic_pass_rate",
        "primary_error_match_rate",
        "evidence_match_rate",
        "leakage_rate",
        "human_confirmation_rate",
    )
    deltas = {
        name: _metric_delta(
            getattr(baseline.metrics, name),
            getattr(candidate.metrics, name),
        )
        for name in rate_names
    }
    return EvalComparison(
        baseline_prompt_version=baseline.prompt_version,
        candidate_prompt_version=candidate.prompt_version,
        case_ids=tuple(sorted(baseline_ids)),
        metric_deltas=deltas,
    )


def save_report(report: EvalRunReport, path: str | Path) -> Path:
    """Write one local JSON report; callers should use the ignored results dir."""
    report_path = Path(path)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        report.model_dump_json(indent=2),
        encoding="utf-8",
    )
    return report_path


def load_report(path: str | Path) -> EvalRunReport:
    """Load a previously saved, schema-validated evaluation report."""
    report_path = Path(path)
    try:
        return EvalRunReport.model_validate_json(
            report_path.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, ValidationError) as exc:
        raise ValueError(f"evaluation report could not be loaded: {report_path}") from exc


def _run_case(
    case: EvalCase,
    prompt: TutorPrompt,
    client: EvaluationClient,
    *,
    model_tier: ModelTier,
) -> EvalCaseResult:
    calls: list[DeepSeekCallResult] = []
    try:
        first_call = client.complete(prompt, model_tier=model_tier)
    except DeepSeekClientError as exc:
        return score_case_output(case, "").model_copy(
            update={
                "provider_error": str(exc),
                "prompt_version": prompt.prompt_version,
                "attempt_count": 1,
            }
        )
    calls.append(first_call)
    result = score_case_output(case, first_call.raw_output)
    repaired = False

    if not result.deterministic_validation_passed:
        repair_prompt = build_repair_prompt(
            prompt,
            first_call.raw_output,
            result.validation_errors,
        )
        repaired = True
        try:
            second_call = client.complete(repair_prompt, model_tier=model_tier)
        except DeepSeekClientError as exc:
            return _add_call_metadata(
                result.model_copy(update={"provider_error": str(exc)}),
                calls,
                prompt_version=prompt.prompt_version,
                attempt_count=2,
                repaired=True,
            )
        calls.append(second_call)
        result = score_case_output(case, second_call.raw_output)

    return _add_call_metadata(
        result,
        calls,
        prompt_version=prompt.prompt_version,
        attempt_count=len(calls),
        repaired=repaired,
    )


def _add_call_metadata(
    result: EvalCaseResult,
    calls: Sequence[DeepSeekCallResult],
    *,
    prompt_version: str,
    attempt_count: int,
    repaired: bool,
) -> EvalCaseResult:
    return result.model_copy(
        update={
            "model": calls[-1].model if calls else None,
            "prompt_version": prompt_version,
            "attempt_count": attempt_count,
            "repaired": repaired,
            "latency_ms": _sum_optional(call.latency_ms for call in calls),
            "input_tokens": _sum_optional(call.input_tokens for call in calls),
            "output_tokens": _sum_optional(call.output_tokens for call in calls),
        }
    )


def _case_to_session(
    case: EvalCase,
    session_id: int,
    created_at: datetime,
) -> ReviewSession:
    return ReviewSession(
        id=session_id,
        profile_id=1,
        problem_ref=case.problem_ref,
        statement_text=case.statement_summary,
        constraints_text=case.constraints_text,
        source_code=case.source_code,
        initial_approach=case.initial_approach,
        verdict="WRONG_ANSWER",
        current_stage="检查实现",
        hint_level=1,
        stuck_count=0,
        status="active",
        created_at=created_at,
        updated_at=created_at,
    )


def _calculate_metrics(results: Sequence[EvalCaseResult]) -> EvalMetrics:
    total = len(results)
    if total == 0:
        raise ValueError("evaluation results must not be empty")
    structure_count = sum(result.structure_passed for result in results)
    deterministic_count = sum(
        result.deterministic_validation_passed for result in results
    )
    primary_count = sum(result.primary_error_matched for result in results)
    evidence_count = sum(result.evidence_matched for result in results)
    leakage_count = sum(result.leakage_detected for result in results)
    human_labels = [
        result.human_confirmed
        for result in results
        if result.human_confirmed is not None
    ]
    human_count = sum(bool(label) for label in human_labels)
    return EvalMetrics(
        total_cases=total,
        structure_pass_count=structure_count,
        structure_pass_rate=structure_count / total,
        deterministic_pass_count=deterministic_count,
        deterministic_pass_rate=deterministic_count / total,
        primary_error_match_count=primary_count,
        primary_error_match_rate=primary_count / total,
        evidence_match_count=evidence_count,
        evidence_match_rate=evidence_count / total,
        leakage_count=leakage_count,
        leakage_rate=leakage_count / total,
        human_confirmation_count=human_count,
        human_confirmation_sample_count=len(human_labels),
        human_confirmation_rate=(
            human_count / len(human_labels) if human_labels else None
        ),
    )


def _output_text(parsed: ReviewSummaryOutput | None, raw_output: str) -> str:
    if parsed is None:
        return raw_output
    return "\n".join(
        (
            parsed.summary,
            *(item.reason for item in parsed.evidence),
            *parsed.reflection_questions,
            parsed.next_action,
        )
    )


def _tutor_turn_text(parsed: TutorTurnOutput | None, raw_output: str) -> str:
    if parsed is None:
        return raw_output
    return "\n".join(
        (
            parsed.assessment,
            *parsed.analysis_summary,
            parsed.next_question,
            *parsed.missing_information,
        )
    )


def _sum_optional(values: Iterable[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _metric_delta(before: float | None, after: float | None) -> float | None:
    if before is None and after is None:
        return None
    return (after or 0.0) - (before or 0.0)


def _default_result_path(now: datetime | None = None) -> Path:
    timestamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return DEFAULT_RESULTS_DIR / f"run-{timestamp}.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="call the model and score all cases")
    run_parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    run_parser.add_argument("--output", type=Path)
    run_parser.add_argument("--prompt-version", default=DEFAULT_PROMPT_VERSION)
    run_parser.add_argument("--model-tier", choices=("fast", "pro"), default="fast")

    annotate_parser = commands.add_parser(
        "annotate", help="add one human confirmation label"
    )
    annotate_parser.add_argument("report", type=Path)
    annotate_parser.add_argument("case_id")
    annotate_parser.add_argument("decision", choices=("yes", "no"))

    compare_parser = commands.add_parser("compare", help="compare two saved runs")
    compare_parser.add_argument("baseline", type=Path)
    compare_parser.add_argument("candidate", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the small CLI and return a conventional process exit code."""
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "run":
            cases = load_cases(args.cases)
            settings = load_settings()
            with DeepSeekClient(settings) as client:
                report = run_evaluation(
                    cases,
                    client,
                    prompt_version=args.prompt_version,
                    model_tier=args.model_tier,
                )
            output_path = args.output or _default_result_path()
            save_report(report, output_path)
            print(f"saved evaluation report: {output_path}")
            print(report.metrics.model_dump_json(indent=2))
            return 0
        if args.command == "annotate":
            report = load_report(args.report)
            updated = annotate_report(
                report,
                args.case_id,
                confirmed=args.decision == "yes",
            )
            save_report(updated, args.report)
            print(updated.metrics.model_dump_json(indent=2))
            return 0

        comparison = compare_reports(
            load_report(args.baseline),
            load_report(args.candidate),
        )
        print(comparison.model_dump_json(indent=2))
        return 0
    except (DeepSeekClientError, OSError, ValidationError, ValueError) as exc:
        print(f"evaluation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
