"""Deterministic problem recommendation and daily-plan generation."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime

from algolens.models import (
    AnalyticsSubmission,
    CodeforcesProblem,
    CodeforcesProblemset,
    DailyPlanItem,
    DailyTrainingPlan,
    ProblemAttemptSummary,
    RecommendationProblem,
    TagWeaknessAssessment,
    TrainingFocusAnalysis,
)

WEAK_TAG_WEIGHT = 35.0
DIFFICULTY_WEIGHT = 30.0
UNRESOLVED_WEIGHT = 20.0
INTERVAL_WEIGHT = 15.0
STRETCH_TARGET_OFFSET = 150


@dataclass(frozen=True)
class _CandidateContext:
    """Internal candidate data used while scoring one daily-plan slot."""

    problem: RecommendationProblem
    last_attempted_at: datetime | None


def build_daily_training_plan(
    problemset: CodeforcesProblemset,
    submissions: Iterable[AnalyticsSubmission],
    training_focus: TrainingFocusAnalysis,
    *,
    current_rating: int | None,
    plan_date: date,
) -> DailyTrainingPlan:
    """Build upsolve, weak-tag, and stretch tasks without network or database calls."""
    submission_items = tuple(submissions)
    solved_problem_keys = {
        _problem_key(item.contest_id, item.problem_index)
        for item in submission_items
        if item.verdict == "OK"
    }
    last_attempts = _latest_attempts(submission_items)
    candidates = _build_candidates(problemset, training_focus.pending_problems, last_attempts)
    weak_tags = training_focus.weak_tags
    selected_keys: set[tuple[int, str]] = set()
    items: list[DailyPlanItem] = []
    notices: list[str] = []

    upsolve = _select_upsolve(
        training_focus.pending_problems,
        candidates,
        solved_problem_keys,
        weak_tags,
        current_rating,
        plan_date,
    )
    if upsolve is None:
        notices.append("暂无待补题：没有找到曾尝试但尚未 AC 的题目。")
    else:
        items.append(upsolve)
        selected_keys.add(_problem_key_from_problem(upsolve.problem))

    weak_tag = _select_weak_tag_problem(
        candidates,
        solved_problem_keys,
        selected_keys,
        weak_tags,
        current_rating,
        plan_date,
    )
    if weak_tag is None:
        notices.append("暂无薄弱标签题：当前没有样本充足且未 AC 的匹配题目。")
    else:
        items.append(weak_tag)
        selected_keys.add(_problem_key_from_problem(weak_tag.problem))

    stretch = _select_stretch_problem(
        candidates,
        solved_problem_keys,
        selected_keys,
        weak_tags,
        current_rating,
        plan_date,
    )
    if stretch is None:
        notices.append("暂无 stretch 题：请先同步题库并确保当前 rating 可用。")
    else:
        items.append(stretch)

    return DailyTrainingPlan(
        plan_date=plan_date,
        items=tuple(items),
        notices=tuple(notices),
    )


def _build_candidates(
    problemset: CodeforcesProblemset,
    pending_problems: Iterable[ProblemAttemptSummary],
    last_attempts: dict[tuple[int, str], datetime],
) -> dict[tuple[int, str], _CandidateContext]:
    """Merge cached problems and pending problems under their stable identity."""
    solved_counts = {
        _problem_key(statistic.contest_id, statistic.index): statistic.solved_count
        for statistic in problemset.problem_statistics
    }
    candidates = {
        _problem_key(problem.contest_id, problem.index): _CandidateContext(
            problem=_to_recommendation_problem(
                problem,
                solved_counts.get(_problem_key(problem.contest_id, problem.index)),
            ),
            last_attempted_at=last_attempts.get(
                _problem_key(problem.contest_id, problem.index)
            ),
        )
        for problem in problemset.problems
    }
    for summary in pending_problems:
        problem_key = _problem_key(summary.contest_id, summary.problem_index)
        candidates.setdefault(
            problem_key,
            _CandidateContext(
                problem=RecommendationProblem(
                    contest_id=summary.contest_id,
                    problem_index=summary.problem_index,
                    name=summary.problem_name,
                    rating=summary.rating,
                    tags=summary.tags,
                ),
                last_attempted_at=last_attempts.get(problem_key),
            ),
        )
    return candidates


def _select_upsolve(
    pending_problems: Iterable[ProblemAttemptSummary],
    candidates: dict[tuple[int, str], _CandidateContext],
    solved_problem_keys: set[tuple[int, str]],
    weak_tags: Iterable[TagWeaknessAssessment],
    current_rating: int | None,
    plan_date: date,
) -> DailyPlanItem | None:
    """Choose the strongest unresolved problem the user has already attempted."""
    pending_keys = {
        _problem_key(summary.contest_id, summary.problem_index)
        for summary in pending_problems
    }
    selected = _best_candidate(
        (
            candidate
            for problem_key, candidate in candidates.items()
            if problem_key in pending_keys and problem_key not in solved_problem_keys
        ),
        weak_tags,
        current_rating,
        plan_date,
    )
    if selected is None:
        return None
    candidate, score = selected
    return DailyPlanItem(
        task_type="upsolve",
        problem=candidate.problem,
        score=score,
        reason="待补题：你已尝试过这道题但尚未 AC，优先完成复盘与补题。",
    )


def _select_weak_tag_problem(
    candidates: dict[tuple[int, str], _CandidateContext],
    solved_problem_keys: set[tuple[int, str]],
    selected_keys: set[tuple[int, str]],
    weak_tags: tuple[TagWeaknessAssessment, ...],
    current_rating: int | None,
    plan_date: date,
) -> DailyPlanItem | None:
    """Choose an unsolved cached problem that exercises a confirmed weak tag."""
    weak_tag_names = {item.tag for item in weak_tags}
    selected = _best_candidate(
        (
            candidate
            for problem_key, candidate in candidates.items()
            if problem_key not in solved_problem_keys
            and problem_key not in selected_keys
            and weak_tag_names.intersection(candidate.problem.tags)
        ),
        weak_tags,
        current_rating,
        plan_date,
    )
    if selected is None:
        return None
    candidate, score = selected
    matched_tags = sorted(weak_tag_names.intersection(candidate.problem.tags))
    return DailyPlanItem(
        task_type="weak_tag",
        problem=candidate.problem,
        score=score,
        reason=f"薄弱标签题：练习「{matched_tags[0]}」以补足已有统计显示的薄弱点。",
    )


def _select_stretch_problem(
    candidates: dict[tuple[int, str], _CandidateContext],
    solved_problem_keys: set[tuple[int, str]],
    selected_keys: set[tuple[int, str]],
    weak_tags: tuple[TagWeaknessAssessment, ...],
    current_rating: int | None,
    plan_date: date,
) -> DailyPlanItem | None:
    """Choose a new unsolved problem near the user's rating plus a small stretch."""
    if current_rating is None:
        return None
    unsolved = [
        candidate
        for problem_key, candidate in candidates.items()
        if problem_key not in solved_problem_keys
        and problem_key not in selected_keys
        and candidate.problem.rating is not None
    ]
    target_rating = current_rating + STRETCH_TARGET_OFFSET
    nearby = [
        candidate
        for candidate in unsolved
        if current_rating <= candidate.problem.rating <= current_rating + 300
    ]
    selected = _best_candidate(
        nearby or unsolved,
        weak_tags,
        current_rating,
        plan_date,
    )
    if selected is None:
        return None
    candidate, score = selected
    fallback = "当前题库中没有目标难度附近的题，" if not nearby else ""
    return DailyPlanItem(
        task_type="stretch",
        problem=candidate.problem,
        score=score,
        reason=(
            f"{fallback}Stretch 题：难度 {candidate.problem.rating}，"
            f"目标难度约为 {target_rating}。"
        ),
    )


def _best_candidate(
    candidates: Iterable[_CandidateContext],
    weak_tags: Iterable[TagWeaknessAssessment],
    current_rating: int | None,
    plan_date: date,
) -> tuple[_CandidateContext, float] | None:
    """Return the highest deterministic score, with a stable problem-ID tie-breaker."""
    weak_tag_names = {item.tag for item in weak_tags}
    scored = [
        (
            candidate,
            _score_candidate(candidate, weak_tag_names, current_rating, plan_date),
        )
        for candidate in candidates
    ]
    if not scored:
        return None
    return min(
        scored,
        key=lambda item: (
            -item[1],
            item[0].problem.rating is None,
            item[0].problem.rating if item[0].problem.rating is not None else 0,
            item[0].problem.contest_id,
            item[0].problem.problem_index,
        ),
    )


def _score_candidate(
    candidate: _CandidateContext,
    weak_tag_names: set[str],
    current_rating: int | None,
    plan_date: date,
) -> float:
    """Score one unsolved candidate using the documented initial weight split."""
    weak_tag_score = (
        WEAK_TAG_WEIGHT if weak_tag_names.intersection(candidate.problem.tags) else 0.0
    )
    difficulty_score = _difficulty_score(candidate.problem.rating, current_rating)
    interval_score = _interval_score(candidate.last_attempted_at, plan_date)
    return weak_tag_score + difficulty_score + UNRESOLVED_WEIGHT + interval_score


def _difficulty_score(rating: int | None, current_rating: int | None) -> float:
    """Return up to 30 points for a rating near the normal training range."""
    if rating is None or current_rating is None:
        return 0.0
    target = current_rating + 100
    distance = abs(rating - target)
    return max(0.0, DIFFICULTY_WEIGHT * (1 - distance / 300))


def _interval_score(last_attempted_at: datetime | None, plan_date: date) -> float:
    """Reward new or sufficiently spaced problems without recommending solved ones."""
    if last_attempted_at is None:
        return INTERVAL_WEIGHT
    days_since_attempt = (plan_date - last_attempted_at.date()).days
    if days_since_attempt >= 7:
        return INTERVAL_WEIGHT
    if days_since_attempt >= 3:
        return INTERVAL_WEIGHT / 2
    return 0.0


def _latest_attempts(
    submissions: Iterable[AnalyticsSubmission],
) -> dict[tuple[int, str], datetime]:
    """Return the latest public submission time for every attempted problem."""
    latest_attempts: dict[tuple[int, str], datetime] = {}
    for submission in submissions:
        problem_key = _problem_key(submission.contest_id, submission.problem_index)
        latest_attempts[problem_key] = max(
            latest_attempts.get(problem_key, submission.submitted_at),
            submission.submitted_at,
        )
    return latest_attempts


def _to_recommendation_problem(
    problem: CodeforcesProblem, solved_count: int | None
) -> RecommendationProblem:
    """Translate a cached Codeforces problem into a recommendation candidate."""
    return RecommendationProblem(
        contest_id=problem.contest_id,
        problem_index=problem.index,
        name=problem.name,
        rating=problem.rating,
        tags=tuple(problem.tags),
        solved_count=solved_count,
    )


def _problem_key(contest_id: int, problem_index: str) -> tuple[int, str]:
    """Return the stable identity shared by submissions, cache rows, and plans."""
    return (contest_id, problem_index)


def _problem_key_from_problem(problem: RecommendationProblem) -> tuple[int, str]:
    """Return the stable identity of one recommendation candidate."""
    return _problem_key(problem.contest_id, problem.problem_index)
