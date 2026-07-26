"""Create an isolated AlgoLens database filled with synthetic demo data."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from algolens.database import (  # noqa: E402
    DailyPlanRepository,
    DatabaseError,
    ProblemRepository,
    ProblemsetCacheRepository,
    ProfileRepository,
    ReviewErrorRepository,
    ReviewSessionRepository,
    SubmissionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (  # noqa: E402
    CodeforcesProblem,
    CodeforcesProblemStatistics,
    CodeforcesProblemset,
    CodeforcesSubmission,
    CodeforcesUser,
    DailyPlanItem,
    DailyTrainingPlan,
    RecommendationProblem,
    ReviewErrorDraft,
    ReviewSessionDraft,
    ReviewSessionState,
)

DEFAULT_OUTPUT_PATH = Path("data/algolens-demo.db")


class DemoDataError(RuntimeError):
    """Raised when demo data cannot be created safely."""


def create_demo_database(
    output_path: str | Path,
    *,
    now: datetime | None = None,
    plan_date: date | None = None,
) -> Path:
    """Create a new database with synthetic submissions, reviews, and a plan."""
    path = Path(output_path)
    if path.exists():
        raise DemoDataError(
            f"目标已存在，不会覆盖：{path}。请换一个文件名后重试。"
        )

    created_at = now or datetime.now(timezone.utc)
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    created_at = created_at.astimezone(timezone.utc)
    local_plan_date = plan_date or date.today()

    initialize_database(path)
    problemset = _build_problemset()

    with connect_database(path) as connection:
        with connection:
            profile_id = ProfileRepository(connection).upsert(
                CodeforcesUser(
                    handle="algolens_demo",
                    rating=1150,
                    maxRating=1214,
                ),
                created_at,
            )
            ProblemsetCacheRepository(connection).replace(problemset, created_at)

            problem_repository = ProblemRepository(connection)
            problem_ids = {
                (problem.contest_id, problem.index): problem_repository.upsert(
                    problem,
                    created_at,
                )
                for problem in problemset.problems
            }
            _save_submissions(
                connection,
                profile_id,
                problem_ids,
                problemset,
                created_at,
            )
            _save_confirmed_reviews(
                connection,
                profile_id,
                problem_ids,
                created_at,
            )
            DailyPlanRepository(connection).replace(
                profile_id,
                _build_daily_plan(problemset, local_plan_date),
                created_at,
            )

    return path


def _build_problemset() -> CodeforcesProblemset:
    """Return a small public-problem catalog used only by the demo profile."""
    problems = [
        CodeforcesProblem(
            contestId=4,
            index="A",
            name="Watermelon",
            rating=800,
            tags=["brute force", "math"],
        ),
        CodeforcesProblem(
            contestId=71,
            index="A",
            name="Way Too Long Words",
            rating=800,
            tags=["strings"],
        ),
        CodeforcesProblem(
            contestId=486,
            index="A",
            name="Calculating Function",
            rating=800,
            tags=["implementation", "math"],
        ),
        CodeforcesProblem(
            contestId=1352,
            index="C",
            name="K-th Not Divisible by n",
            rating=1200,
            tags=["binary search", "math"],
        ),
        CodeforcesProblem(
            contestId=230,
            index="B",
            name="T-primes",
            rating=1300,
            tags=["binary search", "implementation", "math", "number theory"],
        ),
        CodeforcesProblem(
            contestId=455,
            index="A",
            name="Boredom",
            rating=1500,
            tags=["dp"],
        ),
    ]
    solved_counts = [95_000, 87_000, 61_000, 48_000, 25_000, 18_000]
    return CodeforcesProblemset(
        problems=problems,
        problemStatistics=[
            CodeforcesProblemStatistics(
                contestId=problem.contest_id,
                index=problem.index,
                solvedCount=solved_count,
            )
            for problem, solved_count in zip(problems, solved_counts, strict=True)
        ],
    )


def _save_submissions(
    connection: sqlite3.Connection,
    profile_id: int,
    problem_ids: dict[tuple[int, str], int],
    problemset: CodeforcesProblemset,
    created_at: datetime,
) -> None:
    """Save synthetic metadata without including any source code."""
    problems = {
        (problem.contest_id, problem.index): problem
        for problem in problemset.problems
    }
    submissions = (
        (900_000_001, (4, "A"), "OK", 28),
        (900_000_002, (71, "A"), "OK", 24),
        (900_000_003, (486, "A"), "WRONG_ANSWER", 18),
        (900_000_004, (486, "A"), "WRONG_ANSWER", 17),
        (900_000_005, (1352, "C"), "WRONG_ANSWER", 8),
    )
    repository = SubmissionRepository(connection)
    for submission_id, problem_key, verdict, days_ago in submissions:
        submitted_at = created_at - timedelta(days=days_ago)
        repository.insert(
            profile_id,
            problem_ids[problem_key],
            CodeforcesSubmission(
                id=submission_id,
                creationTimeSeconds=max(0, int(submitted_at.timestamp())),
                problem=problems[problem_key],
                verdict=verdict,
                programmingLanguage="GNU C++20",
            ),
            created_at,
        )


def _save_confirmed_reviews(
    connection: sqlite3.Connection,
    profile_id: int,
    problem_ids: dict[tuple[int, str], int],
    created_at: datetime,
) -> None:
    """Save two completed, explicitly confirmed synthetic diagnoses."""
    session_repository = ReviewSessionRepository(connection)
    error_repository = ReviewErrorRepository(connection)
    examples = (
        (
            (486, "A"),
            "Codeforces 486A",
            "给定整数 n，计算交替符号的数列和。",
            "1 <= n <= 10^15",
            "read n\nanswer = n * (n + 1) / 2\nprint answer",
            "直接套用了等差数列求和公式。",
            "WRONG_ANSWER",
            "整型溢出",
            "中间乘法没有先提升到足够大的整数类型。",
            2,
        ),
        (
            (1352, "C"),
            "Codeforces 1352C",
            "找出第 k 个不能被 n 整除的正整数。",
            "2 <= n <= 10^9, 1 <= k <= 10^9",
            "read n, k\nanswer = k + k / n\nprint answer",
            "根据每 n 个数跳过一个倍数来计算。",
            "WRONG_ANSWER",
            "边界条件",
            "当 k 恰好落在分组边界时，偏移量多计算了一次。",
            2,
        ),
    )

    for (
        problem_key,
        problem_ref,
        statement,
        constraints,
        pseudocode,
        approach,
        verdict,
        error_type,
        summary,
        evidence_line,
    ) in examples:
        session = session_repository.create(
            profile_id,
            ReviewSessionDraft(
                problem_id=problem_ids[problem_key],
                problem_ref=problem_ref,
                statement_text=statement,
                constraints_text=constraints,
                source_code=pseudocode,
                initial_approach=approach,
                verdict=verdict,
                learning_pace="guided",
                thinking_mode="fast",
            ),
            created_at,
        )
        session_repository.update_state(
            session.id,
            ReviewSessionState(
                current_stage="完成复盘",
                hint_level=2,
                status="completed",
            ),
            created_at,
        )
        candidate = error_repository.create_candidate(
            session.id,
            ReviewErrorDraft(
                error_type=error_type,
                summary=summary,
                evidence=(
                    {
                        "line": evidence_line,
                        "reason": "该行展示了这次合成复盘的关键错误。",
                    },
                ),
                confidence=0.9,
            ),
            created_at,
        )
        error_repository.update_user_status(
            candidate.id,
            "confirmed",
            created_at,
            user_note="演示数据：模拟用户确认",
        )


def _build_daily_plan(
    problemset: CodeforcesProblemset,
    plan_date: date,
) -> DailyTrainingPlan:
    """Build three explainable demo tasks for the selected local date."""
    problem_by_key = {
        (problem.contest_id, problem.index): problem
        for problem in problemset.problems
    }

    def plan_problem(contest_id: int, index: str) -> RecommendationProblem:
        problem = problem_by_key[(contest_id, index)]
        return RecommendationProblem(
            contest_id=problem.contest_id,
            problem_index=problem.index,
            name=problem.name,
            rating=problem.rating,
            tags=tuple(problem.tags),
        )

    return DailyTrainingPlan(
        plan_date=plan_date,
        items=(
            DailyPlanItem(
                task_type="upsolve",
                problem=plan_problem(1352, "C"),
                reason="待补题：演示记录中尝试过但尚未 AC。",
                score=88,
            ),
            DailyPlanItem(
                task_type="weak_tag",
                problem=plan_problem(230, "B"),
                reason="薄弱标签题：演示统计显示 math 标签正确率偏低。",
                score=80,
            ),
            DailyPlanItem(
                task_type="stretch",
                problem=plan_problem(455, "A"),
                reason="挑战题：难度略高于演示用户的当前 rating。",
                score=72,
            ),
        ),
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="创建不含真实用户数据的 AlgoLens 演示数据库。"
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"新数据库路径（默认：{DEFAULT_OUTPUT_PATH}）",
    )
    return parser.parse_args()


def main() -> int:
    """Run the safe demo-data command and return a process exit code."""
    args = _parse_args()
    try:
        path = create_demo_database(args.output)
    except (DatabaseError, DemoDataError, OSError, ValueError) as exc:
        print(f"无法创建演示数据库：{exc}", file=sys.stderr)
        return 1

    print(f"演示数据库已创建：{path}")
    print("包含 1 个合成用户、5 条提交、2 条已确认错因和 3 项今日训练。")
    print(f"启动命令：DATABASE_PATH={path} .venv/bin/streamlit run app.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
