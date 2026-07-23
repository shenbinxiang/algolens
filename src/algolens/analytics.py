"""Deterministic training analytics derived from stored submissions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from algolens.models import (
    AnalyticsSubmission,
    DifficultyStatistics,
    ErrorCategoryBreakdown,
    ErrorProfileSnapshot,
    ErrorTypeFrequency,
    ErrorTypeTrend,
    PersonalChecklistItem,
    ProblemAttemptSummary,
    ReviewError,
    ReviewErrorType,
    TagStatistics,
    TagWeaknessAssessment,
    TrainingFocusAnalysis,
    TrainingStatistics,
)

DEFAULT_MINIMUM_TAG_ATTEMPTED_PROBLEMS = 3
DEFAULT_MAXIMUM_WEAK_TAG_SOLVE_RATE = 0.5
DEFAULT_MINIMUM_WRONG_ANSWERS = 2
ERROR_PROFILE_WINDOW_DAYS = 30
DEFAULT_CHECKLIST_LIMIT = 5

ALGORITHM_KNOWLEDGE_ERROR_TYPES = frozenset(
    {"算法选择错误", "正确性问题", "时间复杂度"}
)
IMPLEMENTATION_ERROR_TYPES = frozenset(
    {"边界条件", "下标错误", "初始化错误", "整型溢出", "普通实现错误"}
)
_CHECKLIST_TEXT: dict[ReviewErrorType, str] = {
    "读题错误": "提交前重新核对输入、输出、特殊条件和样例含义。",
    "算法选择错误": "写代码前先根据数据范围验证时间复杂度和算法适用条件。",
    "正确性问题": "提交前用一个不变量、手算样例或反例检查做法正确性。",
    "边界条件": "提交前手动模拟最小输入、最大输入和空或单元素情况。",
    "下标错误": "提交前检查循环起点、终点、数组长度和所有下标访问。",
    "初始化错误": "提交前检查累加器、标记数组和每组数据的初始状态。",
    "整型溢出": "提交前估算中间结果上界，并检查是否需要 long long。",
    "时间复杂度": "提交前将最坏复杂度代入最大数据范围估算操作次数。",
    "普通实现错误": "提交前逐段对照伪代码和实现，检查更新顺序与条件分支。",
    "信息不足": "复盘前补全题面、数据范围、自己的思路和关键代码。",
}


def build_error_profile(
    errors: Iterable[ReviewError],
    *,
    now: datetime,
    checklist_limit: int = DEFAULT_CHECKLIST_LIMIT,
) -> ErrorProfileSnapshot:
    """Build a traceable profile from confirmed errors without model calls."""
    normalized_now = _require_aware_utc(now)
    if checklist_limit < 1:
        raise ValueError("checklist_limit must be at least 1")
    active_errors = tuple(
        error
        for error in errors
        if error.user_status in {"confirmed", "edited"}
        and error.confirmed_at is not None
        and _require_aware_utc(error.confirmed_at) <= normalized_now
    )
    frequencies = _build_error_frequencies(active_errors)
    return ErrorProfileSnapshot(
        generated_at=normalized_now,
        total_confirmed_errors=len(active_errors),
        source_error_ids=tuple(sorted(error.id for error in active_errors)),
        frequencies=frequencies,
        trends=_build_error_trends(
            active_errors,
            frequencies,
            now=normalized_now,
        ),
        category_breakdown=_build_error_category_breakdown(active_errors),
        checklist=tuple(
            PersonalChecklistItem(
                error_type=frequency.error_type,
                text=_CHECKLIST_TEXT[frequency.error_type],
                occurrence_count=frequency.count,
                source_error_ids=frequency.source_error_ids,
            )
            for frequency in frequencies[:checklist_limit]
        ),
    )


def _build_error_frequencies(
    errors: tuple[ReviewError, ...],
) -> tuple[ErrorTypeFrequency, ...]:
    counts = Counter(error.error_type for error in errors)
    latest_by_type = {
        error_type: max(
            _require_aware_utc(error.confirmed_at)
            for error in errors
            if error.error_type == error_type and error.confirmed_at is not None
        )
        for error_type in counts
    }
    ordered_types = sorted(
        counts,
        key=lambda error_type: (
            -counts[error_type],
            -latest_by_type[error_type].timestamp(),
            error_type,
        ),
    )
    return tuple(
        ErrorTypeFrequency(
            error_type=error_type,
            count=counts[error_type],
            source_error_ids=tuple(
                sorted(
                    error.id for error in errors if error.error_type == error_type
                )
            ),
        )
        for error_type in ordered_types
    )


def _build_error_trends(
    errors: tuple[ReviewError, ...],
    frequencies: tuple[ErrorTypeFrequency, ...],
    *,
    now: datetime,
) -> tuple[ErrorTypeTrend, ...]:
    recent_start = now - timedelta(days=ERROR_PROFILE_WINDOW_DAYS)
    previous_start = now - timedelta(days=ERROR_PROFILE_WINDOW_DAYS * 2)
    trends: list[ErrorTypeTrend] = []
    for frequency in frequencies:
        same_type = tuple(
            error for error in errors if error.error_type == frequency.error_type
        )
        recent_ids = tuple(
            sorted(
                error.id
                for error in same_type
                if error.confirmed_at is not None
                and recent_start <= _require_aware_utc(error.confirmed_at) <= now
            )
        )
        previous_ids = tuple(
            sorted(
                error.id
                for error in same_type
                if error.confirmed_at is not None
                and previous_start
                <= _require_aware_utc(error.confirmed_at)
                < recent_start
            )
        )
        if not recent_ids and not previous_ids:
            continue
        change = len(recent_ids) - len(previous_ids)
        direction = (
            "increasing"
            if change > 0
            else "decreasing" if change < 0 else "stable"
        )
        trends.append(
            ErrorTypeTrend(
                error_type=frequency.error_type,
                recent_count=len(recent_ids),
                previous_count=len(previous_ids),
                change=change,
                direction=direction,
                recent_source_error_ids=recent_ids,
                previous_source_error_ids=previous_ids,
            )
        )
    return tuple(trends)


def _build_error_category_breakdown(
    errors: tuple[ReviewError, ...],
) -> ErrorCategoryBreakdown:
    algorithm_ids = tuple(
        sorted(
            error.id
            for error in errors
            if error.error_type in ALGORITHM_KNOWLEDGE_ERROR_TYPES
        )
    )
    implementation_ids = tuple(
        sorted(
            error.id
            for error in errors
            if error.error_type in IMPLEMENTATION_ERROR_TYPES
        )
    )
    classified_ids = set(algorithm_ids) | set(implementation_ids)
    other_ids = tuple(
        sorted(error.id for error in errors if error.id not in classified_ids)
    )
    classified_count = len(algorithm_ids) + len(implementation_ids)
    return ErrorCategoryBreakdown(
        algorithm_knowledge_count=len(algorithm_ids),
        implementation_count=len(implementation_ids),
        other_count=len(other_ids),
        algorithm_knowledge_ratio=(
            len(algorithm_ids) / classified_count if classified_count else 0.0
        ),
        implementation_ratio=(
            len(implementation_ids) / classified_count if classified_count else 0.0
        ),
        algorithm_source_error_ids=algorithm_ids,
        implementation_source_error_ids=implementation_ids,
        other_source_error_ids=other_ids,
    )


def _require_aware_utc(value: datetime | None) -> datetime:
    if value is None or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("error profile timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def calculate_training_statistics(
    submissions: Iterable[AnalyticsSubmission], *, recent_limit: int = 10
) -> TrainingStatistics:
    """Calculate submission, rating, and tag statistics without side effects.

    Rating and tag counts describe distinct problems rather than raw submissions.
    This prevents repeat attempts or repeat accepted submissions from overstating
    the number of problems a user has tried or solved.
    """
    if recent_limit < 1:
        raise ValueError("recent_limit must be at least 1")

    submission_items = tuple(submissions)
    solved_problem_keys = {
        _problem_key(submission)
        for submission in submission_items
        if submission.verdict == "OK"
    }
    problem_ratings = _collect_problem_ratings(submission_items)
    problem_tags = _collect_problem_tags(submission_items)

    recent_submissions = tuple(
        sorted(
            submission_items,
            key=lambda submission: (submission.submitted_at, submission.submission_id),
            reverse=True,
        )[:recent_limit]
    )
    return TrainingStatistics(
        submission_count=len(submission_items),
        accepted_submission_count=sum(
            submission.verdict == "OK" for submission in submission_items
        ),
        wrong_answer_count=sum(
            submission.verdict == "WRONG_ANSWER" for submission in submission_items
        ),
        solved_problem_count=len(solved_problem_keys),
        recent_submissions=recent_submissions,
        difficulty_statistics=_build_difficulty_statistics(
            problem_ratings, solved_problem_keys
        ),
        tag_statistics=_build_tag_statistics(problem_tags, solved_problem_keys),
    )


def analyze_training_focus(
    submissions: Iterable[AnalyticsSubmission],
    *,
    minimum_tag_attempted_problems: int = DEFAULT_MINIMUM_TAG_ATTEMPTED_PROBLEMS,
    maximum_weak_tag_solve_rate: float = DEFAULT_MAXIMUM_WEAK_TAG_SOLVE_RATE,
    minimum_wrong_answers: int = DEFAULT_MINIMUM_WRONG_ANSWERS,
) -> TrainingFocusAnalysis:
    """Find upsolve candidates, repeated WA problems, and weak-tag evidence."""
    submission_items = tuple(submissions)
    groups = _group_submissions_by_problem(submission_items)
    statistics = calculate_training_statistics(submission_items)

    return TrainingFocusAnalysis(
        pending_problems=_find_pending_problems(groups),
        repeated_wrong_answer_problems=_find_repeated_wrong_answer_problems(
            groups, minimum_wrong_answers=minimum_wrong_answers
        ),
        tag_assessments=assess_tag_weaknesses(
            statistics.tag_statistics,
            minimum_attempted_problems=minimum_tag_attempted_problems,
            maximum_solve_rate=maximum_weak_tag_solve_rate,
        ),
    )


def _find_pending_problems(
    groups: dict[tuple[int, str], tuple[AnalyticsSubmission, ...]],
) -> tuple[ProblemAttemptSummary, ...]:
    """Return attempted problems that have never received an accepted verdict."""
    pending = [
        _build_problem_summary(
            submissions,
            reason=f"已尝试 {len(submissions)} 次，但尚未 AC。",
        )
        for submissions in groups.values()
        if not _is_solved(submissions)
    ]
    return _sort_problem_summaries(pending)


def _find_repeated_wrong_answer_problems(
    groups: dict[tuple[int, str], tuple[AnalyticsSubmission, ...]],
    *,
    minimum_wrong_answers: int = DEFAULT_MINIMUM_WRONG_ANSWERS,
) -> tuple[ProblemAttemptSummary, ...]:
    """Return problems with at least the configured number of Wrong Answers."""
    if minimum_wrong_answers < 2:
        raise ValueError("minimum_wrong_answers must be at least 2")

    repeated_wrong_answers = []
    for submissions in groups.values():
        wrong_answer_count = _wrong_answer_count(submissions)
        if wrong_answer_count >= minimum_wrong_answers:
            repeated_wrong_answers.append(
                _build_problem_summary(
                    submissions,
                    reason=f"出现 {wrong_answer_count} 次 Wrong Answer，建议复盘。",
                )
            )
    return _sort_problem_summaries(repeated_wrong_answers)


def assess_tag_weaknesses(
    tag_statistics: Iterable[TagStatistics],
    *,
    minimum_attempted_problems: int = DEFAULT_MINIMUM_TAG_ATTEMPTED_PROBLEMS,
    maximum_solve_rate: float = DEFAULT_MAXIMUM_WEAK_TAG_SOLVE_RATE,
) -> tuple[TagWeaknessAssessment, ...]:
    """Assess every tag while withholding weak conclusions for small samples."""
    if minimum_attempted_problems < 1:
        raise ValueError("minimum_attempted_problems must be at least 1")
    if not 0.0 <= maximum_solve_rate <= 1.0:
        raise ValueError("maximum_solve_rate must be between 0 and 1")

    assessments = []
    for statistic in tag_statistics:
        solve_rate = _solve_rate(statistic)
        if statistic.attempted_problem_count < minimum_attempted_problems:
            status = "insufficient_sample"
            reason = (
                f"样本不足：仅尝试 {statistic.attempted_problem_count} 道题，"
                f"至少需要 {minimum_attempted_problems} 道题才会判断薄弱标签。"
            )
        elif solve_rate <= maximum_solve_rate:
            status = "weak"
            reason = (
                f"已尝试 {statistic.attempted_problem_count} 道题，仅 AC "
                f"{statistic.solved_problem_count} 道，解题率 {solve_rate:.0%}。"
            )
        else:
            status = "not_weak"
            reason = (
                f"已尝试 {statistic.attempted_problem_count} 道题，AC "
                f"{statistic.solved_problem_count} 道，解题率 {solve_rate:.0%}。"
            )
        assessments.append(
            TagWeaknessAssessment(
                tag=statistic.tag,
                attempted_problem_count=statistic.attempted_problem_count,
                solved_problem_count=statistic.solved_problem_count,
                solve_rate=solve_rate,
                status=status,
                reason=reason,
            )
        )
    return tuple(
        sorted(
            assessments,
            key=lambda item: (item.status != "weak", item.solve_rate, item.tag),
        )
    )


def _problem_key(submission: AnalyticsSubmission) -> tuple[int, str]:
    """Return the stable Codeforces identity for one problem."""
    return (submission.contest_id, submission.problem_index)


def _group_submissions_by_problem(
    submissions: Iterable[AnalyticsSubmission],
) -> dict[tuple[int, str], tuple[AnalyticsSubmission, ...]]:
    """Group submissions under their stable Codeforces problem identity."""
    mutable_groups: dict[tuple[int, str], list[AnalyticsSubmission]] = {}
    for submission in submissions:
        mutable_groups.setdefault(_problem_key(submission), []).append(submission)
    return {key: tuple(value) for key, value in mutable_groups.items()}


def _build_problem_summary(
    submissions: tuple[AnalyticsSubmission, ...], *, reason: str
) -> ProblemAttemptSummary:
    """Build one display-ready problem summary from a non-empty submission group."""
    latest_submission = max(
        submissions,
        key=lambda submission: (submission.submitted_at, submission.submission_id),
    )
    ratings = [item.rating for item in submissions if item.rating is not None]
    tags = tuple(sorted({tag for item in submissions for tag in item.tags}))
    return ProblemAttemptSummary(
        contest_id=latest_submission.contest_id,
        problem_index=latest_submission.problem_index,
        problem_name=latest_submission.problem_name,
        rating=min(ratings) if ratings else None,
        tags=tags,
        submission_count=len(submissions),
        wrong_answer_count=_wrong_answer_count(submissions),
        is_solved=_is_solved(submissions),
        latest_submitted_at=latest_submission.submitted_at,
        reason=reason,
    )


def _sort_problem_summaries(
    summaries: Iterable[ProblemAttemptSummary],
) -> tuple[ProblemAttemptSummary, ...]:
    """Put the most repeated and most recently attempted problems first."""
    return tuple(
        sorted(
            summaries,
            key=lambda item: (
                -item.wrong_answer_count,
                -item.submission_count,
                -item.latest_submitted_at.timestamp(),
                item.contest_id,
                item.problem_index,
            ),
        )
    )


def _wrong_answer_count(submissions: Iterable[AnalyticsSubmission]) -> int:
    """Count Codeforces Wrong Answer verdicts in one problem group."""
    return sum(item.verdict == "WRONG_ANSWER" for item in submissions)


def _is_solved(submissions: Iterable[AnalyticsSubmission]) -> bool:
    """Return whether any submission in the group was accepted."""
    return any(item.verdict == "OK" for item in submissions)


def _solve_rate(statistic: TagStatistics) -> float:
    """Return a safe solved-problem ratio for one tag."""
    if statistic.attempted_problem_count == 0:
        return 0.0
    return statistic.solved_problem_count / statistic.attempted_problem_count


def _collect_problem_ratings(
    submissions: Iterable[AnalyticsSubmission],
) -> dict[tuple[int, str], int | None]:
    """Collect one deterministic rating per problem, tolerating missing ratings."""
    ratings_by_problem: dict[tuple[int, str], set[int]] = {}
    for submission in submissions:
        problem_key = _problem_key(submission)
        ratings_by_problem.setdefault(problem_key, set())
        if submission.rating is not None:
            ratings_by_problem[problem_key].add(submission.rating)

    return {
        problem_key: min(ratings) if ratings else None
        for problem_key, ratings in ratings_by_problem.items()
    }


def _collect_problem_tags(
    submissions: Iterable[AnalyticsSubmission],
) -> dict[tuple[int, str], set[str]]:
    """Collect tags per problem without counting repeated tags twice."""
    tags_by_problem: dict[tuple[int, str], set[str]] = {}
    for submission in submissions:
        tags_by_problem.setdefault(_problem_key(submission), set()).update(submission.tags)
    return tags_by_problem


def _build_difficulty_statistics(
    problem_ratings: dict[tuple[int, str], int | None],
    solved_problem_keys: set[tuple[int, str]],
) -> tuple[DifficultyStatistics, ...]:
    """Group distinct problems by exact rating, placing unrated problems last."""
    problem_keys_by_rating: dict[int | None, set[tuple[int, str]]] = {}
    for problem_key, rating in problem_ratings.items():
        problem_keys_by_rating.setdefault(rating, set()).add(problem_key)

    return tuple(
        DifficultyStatistics(
            rating=rating,
            attempted_problem_count=len(problem_keys),
            solved_problem_count=len(problem_keys & solved_problem_keys),
        )
        for rating, problem_keys in sorted(
            problem_keys_by_rating.items(),
            key=lambda item: (item[0] is None, item[0] if item[0] is not None else 0),
        )
    )


def _build_tag_statistics(
    problem_tags: dict[tuple[int, str], set[str]],
    solved_problem_keys: set[tuple[int, str]],
) -> tuple[TagStatistics, ...]:
    """Group distinct problems by tag and sort the most-attempted tags first."""
    problem_keys_by_tag: dict[str, set[tuple[int, str]]] = {}
    for problem_key, tags in problem_tags.items():
        for tag in tags:
            problem_keys_by_tag.setdefault(tag, set()).add(problem_key)

    statistics = [
        TagStatistics(
            tag=tag,
            attempted_problem_count=len(problem_keys),
            solved_problem_count=len(problem_keys & solved_problem_keys),
        )
        for tag, problem_keys in problem_keys_by_tag.items()
    ]
    return tuple(
        sorted(
            statistics,
            key=lambda item: (-item.attempted_problem_count, item.tag),
        )
    )
