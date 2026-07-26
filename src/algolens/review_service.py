"""Guided-review orchestration with one bounded model-output repair retry."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Literal, Protocol, TypeAlias

from algolens.database import (
    AgentRunRepository,
    DatabaseError,
    ReviewMessageRepository,
    ReviewSessionRepository,
    SubmissionRepository,
    UserPreferenceRepository,
    connect_database,
    initialize_database,
)
from algolens.cf_client import CodeforcesClientError
from algolens.memory_service import MemoryService, MemoryServiceError
from algolens.models import (
    AgentRunDraft,
    AgentValidationStatus,
    DeepSeekCallResult,
    LearningPace,
    ReviewAction,
    ReviewActionResult,
    ReviewMessage,
    ReviewMessageDraft,
    ReviewPageState,
    ReviewSession,
    ReviewSessionDraft,
    ReviewSessionState,
    SubmissionReviewSource,
    ReviewTurnResult,
    CodeforcesContest,
    CodeforcesProblemReference,
    ImportedProblemStatement,
    ThinkingMode,
    TutorTurnOutput,
)
from algolens.problem_statement_client import (
    ProblemStatementClientError,
    parse_codeforces_problem_url,
)
from algolens.prompts import (
    PromptLoadError,
    TutorPrompt,
    build_repair_prompt,
    build_tutor_prompt,
)
from algolens.tutor_agent import (
    DeepSeekClientError,
    ModelTier,
    model_tier_for_thinking_mode,
)
from algolens.validators import (
    AgentOutputValidationError,
    validate_tutor_turn,
)


class TutorCompletionClient(Protocol):
    """Provider method required by the guided-review service."""

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: ModelTier = "fast",
    ) -> DeepSeekCallResult:
        """Return one raw model call result without performing persistence."""
        ...


class ContestPhaseClient(Protocol):
    """Official API method needed before any statement-page request."""

    def get_contest(self, contest_id: int) -> CodeforcesContest:
        """Return one anonymous public regular contest."""
        ...


class StatementPageClient(Protocol):
    """Restricted HTML method needed after the finished-contest gate."""

    def fetch(
        self,
        reference: CodeforcesProblemReference,
    ) -> ImportedProblemStatement:
        """Return one cleaned public statement."""
        ...


ReviewProgressStage: TypeAlias = Literal[
    "loading_review",
    "retrieving_memory",
    "building_context",
    "waiting_model",
    "validating_output",
    "repair_retry",
    "saving_result",
    "completed",
]


@dataclass(frozen=True)
class ReviewProgressEvent:
    """One real guided-review pipeline transition reported to the page."""

    stage: ReviewProgressStage
    elapsed_ms: int
    attempt: Literal[1, 2] | None = None
    model_latency_ms: int | None = None


ReviewProgressCallback: TypeAlias = Callable[[ReviewProgressEvent], None]


@dataclass(frozen=True)
class ReviewRetryOptions:
    """Safe parameters for retrying a user action already stored locally."""

    hint_increase_limit: Literal[0, 1]
    pseudocode_unlocked: bool


class ReviewServiceError(RuntimeError):
    """Base class for user-actionable guided-review failures."""


class ReviewSessionNotFoundError(ReviewServiceError):
    """Raised when a requested local review session does not exist."""


class ReviewSessionInactiveError(ReviewServiceError):
    """Raised when a completed or abandoned session receives another turn."""


class ReviewProviderError(ReviewServiceError):
    """Raised when the configured model provider cannot return a result."""


class ReviewOutputValidationError(ReviewServiceError):
    """Raised after both the initial and repair outputs fail validation."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(errors)
        super().__init__(
            "模型连续两次返回无效内容，"
            "请补充题面、数据范围或思路后重试。"
        )


class ReviewPersistenceError(ReviewServiceError):
    """Raised when a review result cannot be committed atomically."""


class ReviewActionError(ReviewServiceError):
    """Raised when a page action violates the deterministic hint rules."""


class ReviewProblemImportError(ReviewServiceError):
    """Raised when a problem cannot safely become editable review context."""


class ReviewProblemImportService:
    """Gate public statement HTML behind official contest-phase validation."""

    def __init__(
        self,
        contest_client: ContestPhaseClient,
        statement_client: StatementPageClient,
    ) -> None:
        self._contest_client = contest_client
        self._statement_client = statement_client

    def import_from_url(self, url: str) -> ImportedProblemStatement:
        """Import only a finished anonymous public regular CF problem."""
        try:
            reference = parse_codeforces_problem_url(url)
            contest = self._contest_client.get_contest(reference.contest_id)
            if contest.phase != "FINISHED":
                raise ReviewProblemImportError(
                    "该 Codeforces 比赛尚未结束，AlgoLens 不提供赛中题面导入。"
                )
            return self._statement_client.fetch(reference)
        except ReviewProblemImportError:
            raise
        except (CodeforcesClientError, ProblemStatementClientError) as exc:
            raise ReviewProblemImportError(str(exc)) from exc


class ReviewSessionService:
    """Persist review-page inputs, actions, and refreshable conversation state."""

    _ACTION_CONTENT = {
        "more_hint": "请再提示一点。",
        "different_angle": "请换个角度引导我。",
        "stuck": "我卡住了。",
        "unlock_pseudocode": "用户已明确解锁伪代码提示。",
    }
    _MAX_ANSWER_CHARS = 5_000

    def __init__(
        self,
        database_path: str | Path,
        *,
        owner_profile_id: int | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._database_path = Path(database_path)
        self._owner_profile_id = owner_profile_id
        self._now = now or (lambda: datetime.now(timezone.utc))

    def create_session(
        self,
        profile_id: int,
        draft: ReviewSessionDraft,
    ) -> ReviewPageState:
        """Create an active review from validated manual problem input."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            with connection:
                timestamp = self._get_utc_now()
                session = ReviewSessionRepository(connection).create(
                    profile_id,
                    draft,
                    timestamp,
                )
                UserPreferenceRepository(connection).set_thinking_mode(
                    profile_id,
                    draft.thinking_mode,
                    timestamp,
                )
                UserPreferenceRepository(connection).set_learning_pace(
                    profile_id,
                    draft.learning_pace,
                    timestamp,
                )
            return ReviewPageState(session=session, messages=())
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法创建复盘会话，请确认已同步 Handle 后重试。"
            ) from exc
        finally:
            connection.close()

    def load_default_thinking_mode(self, profile_id: int) -> ThinkingMode:
        """Load the profile default used when starting a new review."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return UserPreferenceRepository(connection).get_thinking_mode(
                profile_id
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法读取思考模式偏好，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def list_source_submissions(
        self,
        profile_id: int,
        *,
        limit: int = 50,
    ) -> tuple[SubmissionReviewSource, ...]:
        """Load recent authenticated own submissions for local review prefill."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return SubmissionRepository(connection).list_review_sources(
                profile_id,
                limit=limit,
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法读取本人提交源码，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def load_default_learning_pace(self, profile_id: int) -> LearningPace:
        """Load the profile default used when starting a new review."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return UserPreferenceRepository(connection).get_learning_pace(
                profile_id
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法读取学习节奏偏好，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def update_thinking_mode(
        self,
        session_id: int,
        thinking_mode: ThinkingMode,
    ) -> ReviewSession:
        """Persist an active review's mode and the profile's future default."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if thinking_mode not in {"fast", "deep"}:
            raise ValueError("thinking_mode must be fast or deep")
        self._prepare_database()
        connection = self._connect()
        try:
            timestamp = self._get_utc_now()
            with connection:
                sessions = ReviewSessionRepository(connection)
                existing = sessions.get(session_id)
                if existing is None:
                    raise DatabaseError("active review session was not found")
                self._assert_profile_owned(existing.profile_id)
                session = sessions.update_thinking_mode(
                    session_id,
                    thinking_mode,
                    timestamp,
                )
                UserPreferenceRepository(connection).set_thinking_mode(
                    session.profile_id,
                    thinking_mode,
                    timestamp,
                )
            return session
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法保存思考模式，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def update_learning_pace(
        self,
        session_id: int,
        learning_pace: LearningPace,
    ) -> ReviewSession:
        """Persist an active review's pace and the profile's future default."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if learning_pace not in {"guided", "fast_locate", "deep_diagnosis"}:
            raise ValueError("learning_pace is invalid")
        self._prepare_database()
        connection = self._connect()
        try:
            timestamp = self._get_utc_now()
            with connection:
                sessions = ReviewSessionRepository(connection)
                existing = sessions.get(session_id)
                if existing is None:
                    raise DatabaseError("active review session was not found")
                self._assert_profile_owned(existing.profile_id)
                session = sessions.update_learning_pace(
                    session_id,
                    learning_pace,
                    timestamp,
                )
                UserPreferenceRepository(connection).set_learning_pace(
                    session.profile_id,
                    learning_pace,
                    timestamp,
                )
            return session
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法保存学习节奏，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def load_latest_active(self, profile_id: int) -> ReviewPageState | None:
        """Restore the profile's latest active review after a page refresh."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            session = ReviewSessionRepository(connection).get_latest_active(
                profile_id
            )
            if session is None:
                return None
            return self._build_page_state(connection, session)
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法恢复本地复盘，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def load_session(self, session_id: int) -> ReviewPageState:
        """Load one review and its full locally persisted conversation."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        self._prepare_database()
        connection = self._connect()
        try:
            session = ReviewSessionRepository(connection).get(session_id)
            if session is None:
                raise ReviewSessionNotFoundError(
                    "复盘会话不存在，请重新选择题目。"
                )
            return self._build_page_state(connection, session)
        except ReviewServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法读取本地复盘，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def get_retry_options(
        self,
        page_state: ReviewPageState,
    ) -> ReviewRetryOptions | None:
        """Return retry parameters only while the last saved action is unanswered."""
        if page_state.session.status != "active" or not page_state.messages:
            return None
        last_message = page_state.messages[-1]
        if last_message.role == "assistant" or last_message.structured_data is None:
            return None
        action = last_message.structured_data.get("action")
        if not isinstance(action, str) or action not in {
            "answer",
            "more_hint",
            "different_angle",
            "stuck",
            "unlock_pseudocode",
        }:
            return None
        return ReviewRetryOptions(
            hint_increase_limit=self._hint_increase_limit(
                action,
                page_state.session.stuck_count,
            ),
            pseudocode_unlocked=page_state.pseudocode_unlocked,
        )

    def record_action(
        self,
        session_id: int,
        action: ReviewAction,
        *,
        content: str | None = None,
    ) -> ReviewActionResult:
        """Persist one user action and return its allowed hint-level increase."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if action not in self._ACTION_CONTENT and action != "answer":
            raise ReviewActionError(
                "不支持的复盘操作，请刷新页面后重试。"
            )
        self._prepare_database()
        connection = self._connect()
        try:
            sessions = ReviewSessionRepository(connection)
            session = self._require_active_session(sessions, session_id)
            messages = ReviewMessageRepository(connection).list_for_session(
                session_id
            )
            already_unlocked = self._pseudocode_is_unlocked(messages)
            message_content, role = self._action_message(
                action,
                content,
                session=session,
                already_unlocked=already_unlocked,
            )
            stuck_count = self._next_stuck_count(session.stuck_count, action)
            hint_increase_limit = self._hint_increase_limit(
                action,
                stuck_count,
            )
            next_hint_level = min(
                4,
                session.hint_level + hint_increase_limit,
            )
            state = ReviewSessionState(
                current_stage=session.current_stage,
                hint_level=next_hint_level,
                stuck_count=stuck_count,
                status=session.status,
            )
            timestamp = self._get_utc_now()
            with connection:
                updated_session = sessions.update_state(
                    session_id,
                    state,
                    timestamp,
                )
                message = ReviewMessageRepository(connection).create(
                    session_id,
                    ReviewMessageDraft(
                        role=role,
                        content=message_content,
                        structured_data={"action": action},
                    ),
                    timestamp,
                )
            return ReviewActionResult(
                session=updated_session,
                message=message,
                hint_increase_limit=hint_increase_limit,
                pseudocode_unlocked=(
                    already_unlocked or action == "unlock_pseudocode"
                ),
            )
        except ReviewServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法保存本轮复盘操作，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def complete_session(self, session_id: int) -> ReviewPageState:
        """Mark a review completed and save a visible local lifecycle event."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        self._prepare_database()
        connection = self._connect()
        try:
            sessions = ReviewSessionRepository(connection)
            session = self._require_active_session(sessions, session_id)
            timestamp = self._get_utc_now()
            with connection:
                completed = sessions.update_state(
                    session_id,
                    ReviewSessionState(
                        current_stage=session.current_stage,
                        hint_level=session.hint_level,
                        stuck_count=session.stuck_count,
                        status="completed",
                    ),
                    timestamp,
                )
                ReviewMessageRepository(connection).create(
                    session_id,
                    ReviewMessageDraft(
                        role="system_event",
                        content="复盘已结束，会话记录已保存在本机。",
                        structured_data={"action": "complete"},
                    ),
                    timestamp,
                )
            return self._build_page_state(connection, completed)
        except ReviewServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法结束复盘，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def _action_message(
        self,
        action: ReviewAction,
        content: str | None,
        *,
        session: ReviewSession,
        already_unlocked: bool,
    ) -> tuple[str, str]:
        if action == "answer":
            normalized = (content or "").strip()
            if not normalized:
                raise ReviewActionError(
                    "回答不能为空，请写下你的当前想法。"
                )
            if len(normalized) > self._MAX_ANSWER_CHARS:
                raise ReviewActionError("单次回答不能超过 5000 个字符。")
            return normalized, "user"
        if action == "unlock_pseudocode":
            if session.hint_level < 3:
                raise ReviewActionError(
                    "提示达到等级 3 后才能解锁伪代码。"
                )
            if already_unlocked:
                raise ReviewActionError("当前复盘已经解锁伪代码。")
            return self._ACTION_CONTENT[action], "system_event"
        return self._ACTION_CONTENT[action], "user"

    @staticmethod
    def _next_stuck_count(current: int, action: ReviewAction) -> int:
        if action == "stuck":
            return current + 1
        if action == "unlock_pseudocode":
            return current
        return 0

    @staticmethod
    def _hint_increase_limit(action: ReviewAction, stuck_count: int) -> int:
        if action in {"more_hint", "unlock_pseudocode"}:
            return 1
        if action == "stuck" and stuck_count >= 2:
            return 1
        return 0

    @staticmethod
    def _pseudocode_is_unlocked(messages: Sequence[ReviewMessage]) -> bool:
        return any(
            message.structured_data is not None
            and message.structured_data.get("action") == "unlock_pseudocode"
            for message in messages
        )

    def _require_active_session(
        self,
        repository: ReviewSessionRepository,
        session_id: int,
    ) -> ReviewSession:
        session = repository.get(session_id, self._owner_profile_id)
        if session is None:
            raise ReviewSessionNotFoundError(
                "复盘会话不存在，请重新选择题目。"
            )
        self._assert_profile_owned(session.profile_id)
        if session.status != "active":
            raise ReviewSessionInactiveError(
                "该复盘已经结束，不能继续操作。"
            )
        return session

    def _build_page_state(
        self,
        connection: sqlite3.Connection,
        session: ReviewSession,
    ) -> ReviewPageState:
        self._assert_profile_owned(session.profile_id)
        messages = ReviewMessageRepository(connection).list_for_session(
            session.id
        )
        return ReviewPageState(
            session=session,
            messages=messages,
            pseudocode_unlocked=self._pseudocode_is_unlocked(messages),
        )

    def _assert_profile_owned(self, profile_id: int) -> None:
        if (
            self._owner_profile_id is not None
            and profile_id != self._owner_profile_id
        ):
            raise ReviewSessionNotFoundError(
                "复盘会话不存在，请重新选择题目。"
            )

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise ReviewPersistenceError(
                "无法初始化本地复盘数据，"
                "请检查数据库路径和权限。"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        try:
            return connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法打开本地复盘数据，请检查数据库路径和权限。"
            ) from exc

    def _get_utc_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError(
                "review session clock must return a timezone-aware datetime"
            )
        return now.astimezone(timezone.utc)


class ReviewService:
    """Run, validate, trace, and persist one guided Tutor conversation turn."""

    def __init__(
        self,
        database_path: str | Path,
        client: TutorCompletionClient,
        *,
        owner_profile_id: int | None = None,
        now: Callable[[], datetime] | None = None,
        prompt_dir: str | Path | None = None,
        timer: Callable[[], float] | None = None,
        progress_interval_seconds: float = 0.25,
    ) -> None:
        self._database_path = Path(database_path)
        self._client = client
        self._owner_profile_id = owner_profile_id
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._prompt_dir = prompt_dir
        self._timer = timer or monotonic
        if progress_interval_seconds <= 0:
            raise ValueError("progress_interval_seconds must be positive")
        self._progress_interval_seconds = progress_interval_seconds

    def run_turn(
        self,
        session_id: int,
        *,
        memory_summaries: Sequence[str] | None = None,
        hint_increase_limit: Literal[0, 1] = 1,
        pseudocode_unlocked: bool = False,
        progress: ReviewProgressCallback | None = None,
    ) -> ReviewTurnResult:
        """Run one turn, retry validation once, and save only valid output."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        if hint_increase_limit not in {0, 1}:
            raise ValueError("hint_increase_limit must be zero or one")
        started_at = self._timer()
        model_latencies: list[int] = []

        def report(
            stage: ReviewProgressStage,
            *,
            attempt: Literal[1, 2] | None = None,
        ) -> None:
            if progress is None:
                return
            elapsed_ms = max(0, round((self._timer() - started_at) * 1_000))
            progress(
                ReviewProgressEvent(
                    stage=stage,
                    elapsed_ms=elapsed_ms,
                    attempt=attempt,
                    model_latency_ms=(
                        sum(model_latencies) if model_latencies else None
                    ),
                )
            )

        def call_provider(
            prompt_to_send: TutorPrompt,
            *,
            attempt: Literal[1, 2],
        ) -> DeepSeekCallResult:
            report("waiting_model", attempt=attempt)
            if progress is None:
                return self._call_provider(prompt_to_send, model_tier)
            executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="algolens-model-wait",
            )
            future = executor.submit(
                self._call_provider,
                prompt_to_send,
                model_tier,
            )
            try:
                while True:
                    try:
                        return future.result(
                            timeout=self._progress_interval_seconds
                        )
                    except FutureTimeoutError:
                        report("waiting_model", attempt=attempt)
            finally:
                executor.shutdown(wait=False, cancel_futures=True)

        report("loading_review")
        session, messages = self._load_context(session_id)
        model_tier = model_tier_for_thinking_mode(session.thinking_mode)
        report("retrieving_memory")
        if memory_summaries is None:
            try:
                memory_summaries = MemoryService(
                    self._database_path,
                    owner_profile_id=self._owner_profile_id,
                    now=self._now,
                ).retrieve_relevant_memories(
                    session_id
                ).to_prompt_summaries()
            except MemoryServiceError as exc:
                raise ReviewServiceError(
                    "无法读取相关历史记忆，请检查本地数据后重试。"
                ) from exc
        report("building_context")
        try:
            prompt = build_tutor_prompt(
                session,
                messages,
                memory_summaries=memory_summaries,
                prompt_dir=self._prompt_dir,
            )
        except (PromptLoadError, TypeError, ValueError) as exc:
            raise ReviewServiceError(
                "无法构建复盘上下文，"
                "请检查本地 Prompt 文件后重试。"
            ) from exc

        first_call = call_provider(prompt, attempt=1)
        if first_call.latency_ms is not None:
            model_latencies.append(first_call.latency_ms)
        report("validating_output", attempt=1)
        try:
            output = validate_tutor_turn(first_call.raw_output)
        except AgentOutputValidationError as first_error:
            self._save_failed_run(
                session.id,
                first_call,
                "retried",
                first_error.errors,
                learning_pace=session.learning_pace,
                thinking_mode=session.thinking_mode,
            )
            report("repair_retry", attempt=2)
            repair_prompt = build_repair_prompt(
                prompt,
                first_call.raw_output,
                first_error.errors,
            )
            second_call = call_provider(repair_prompt, attempt=2)
            if second_call.latency_ms is not None:
                model_latencies.append(second_call.latency_ms)
            report("validating_output", attempt=2)
            try:
                output = validate_tutor_turn(second_call.raw_output)
            except AgentOutputValidationError as second_error:
                self._save_failed_run(
                    session.id,
                    second_call,
                    "failed",
                    second_error.errors,
                    learning_pace=session.learning_pace,
                    thinking_mode=session.thinking_mode,
                )
                raise ReviewOutputValidationError(
                    second_error.errors
                ) from second_error
            report("saving_result")
            result = self._save_success(
                session,
                second_call,
                output,
                repaired=True,
            )
            report("completed")
            return result

        report("saving_result")
        result = self._save_success(
            session,
            first_call,
            output,
            repaired=False,
        )
        report("completed")
        return result

    def _load_context(
        self, session_id: int
    ) -> tuple[ReviewSession, tuple[ReviewMessage, ...]]:
        self._prepare_database()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法打开本地复盘数据，请检查数据库路径和权限。"
            ) from exc
        try:
            sessions = ReviewSessionRepository(connection)
            session = sessions.get(session_id)
            if session is None:
                raise ReviewSessionNotFoundError(
                    "复盘会话不存在，请重新选择题目。"
                )
            if (
                self._owner_profile_id is not None
                and session.profile_id != self._owner_profile_id
            ):
                raise ReviewSessionNotFoundError(
                    "复盘会话不存在，请重新选择题目。"
                )
            if session.status != "active":
                raise ReviewSessionInactiveError(
                    "该复盘已经结束，不能继续发送提示。"
                )
            messages = ReviewMessageRepository(connection).list_for_session(
                session_id
            )
            return session, messages
        except ReviewServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "读取本地复盘数据失败，请刷新后重试。"
            ) from exc
        finally:
            connection.close()

    def _call_provider(
        self, prompt: TutorPrompt, model_tier: ModelTier
    ) -> DeepSeekCallResult:
        try:
            return self._client.complete(prompt, model_tier=model_tier)
        except DeepSeekClientError as exc:
            raise ReviewProviderError(
                f"模型服务调用失败：{exc}"
            ) from exc

    def _save_failed_run(
        self,
        session_id: int,
        call: DeepSeekCallResult,
        status: AgentValidationStatus,
        errors: tuple[str, ...],
        *,
        learning_pace: LearningPace,
        thinking_mode: ThinkingMode,
    ) -> None:
        draft = self._build_run_draft(
            session_id,
            call,
            status=status,
            validation_errors=errors,
            learning_pace=learning_pace,
            thinking_mode=thinking_mode,
        )
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法保存模型调用记录，请检查数据库权限。"
            ) from exc
        try:
            with connection:
                AgentRunRepository(connection).create(draft, self._get_utc_now())
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "保存模型调用记录失败，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def _save_success(
        self,
        session: ReviewSession,
        call: DeepSeekCallResult,
        output: TutorTurnOutput,
        *,
        repaired: bool,
    ) -> ReviewTurnResult:
        parsed_output = output.model_dump(mode="json")
        run_draft = self._build_run_draft(
            session.id,
            call,
            status="passed",
            parsed_output=parsed_output,
            learning_pace=session.learning_pace,
            thinking_mode=session.thinking_mode,
        )
        message_draft = ReviewMessageDraft(
            role="assistant",
            content=output.response,
            structured_data=parsed_output,
        )
        state = ReviewSessionState(
            current_stage=session.current_stage,
            hint_level=session.hint_level,
            stuck_count=session.stuck_count,
            status=session.status,
        )
        timestamp = self._get_utc_now()
        try:
            connection = connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "无法保存复盘结果，请检查数据库路径和权限。"
            ) from exc
        try:
            with connection:
                AgentRunRepository(connection).create(run_draft, timestamp)
                assistant_message = ReviewMessageRepository(connection).create(
                    session.id,
                    message_draft,
                    timestamp,
                )
                updated_session = ReviewSessionRepository(connection).update_state(
                    session.id,
                    state,
                    timestamp,
                )
        except (DatabaseError, sqlite3.Error) as exc:
            raise ReviewPersistenceError(
                "保存复盘结果失败，本次更改已全部回滚。"
            ) from exc
        finally:
            connection.close()
        return ReviewTurnResult(
            session=updated_session,
            assistant_message=assistant_message,
            output=output,
            repaired=repaired,
        )

    @staticmethod
    def _build_run_draft(
        session_id: int,
        call: DeepSeekCallResult,
        *,
        status: AgentValidationStatus,
        learning_pace: LearningPace,
        thinking_mode: ThinkingMode,
        parsed_output: dict[str, object] | None = None,
        validation_errors: tuple[str, ...] | None = None,
    ) -> AgentRunDraft:
        return AgentRunDraft(
            session_id=session_id,
            model=call.model,
            prompt_version=call.prompt_version,
            input_summary={
                **call.input_summary,
                "learning_pace": learning_pace,
                "thinking_mode": thinking_mode,
            },
            raw_output=call.raw_output,
            parsed_output=parsed_output,
            validation_status=status,
            validation_errors=validation_errors,
            latency_ms=call.latency_ms,
            input_tokens=call.input_tokens,
            output_tokens=call.output_tokens,
        )

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise ReviewPersistenceError(
                "无法初始化本地复盘数据，"
                "请检查数据库路径和权限。"
            ) from exc

    def _get_utc_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError(
                "review service clock must return a timezone-aware datetime"
            )
        return now.astimezone(timezone.utc)
