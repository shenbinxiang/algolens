"""Candidate diagnosis generation and confirmation-aware memory writes."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from algolens.analytics import build_error_profile as calculate_error_profile
from algolens.database import (
    AgentRunRepository,
    DatabaseError,
    ProblemRepository,
    ReviewErrorRepository,
    ReviewMessageRepository,
    ReviewSessionRepository,
    connect_database,
    initialize_database,
)
from algolens.models import (
    AgentRunDraft,
    AgentValidationStatus,
    DeepSeekCallResult,
    ErrorProfileSnapshot,
    LearningPace,
    MemoryRetrievalResult,
    RelevantMemory,
    ReviewCompletionResult,
    ReviewError,
    ReviewErrorDraft,
    ReviewErrorEdit,
    ReviewErrorStatus,
    ReviewErrorType,
    ReviewMessage,
    ReviewMessageDraft,
    ReviewMemoryRecord,
    ReviewSession,
    ReviewSessionState,
    ReviewSummaryOutput,
    ThinkingMode,
)
from algolens.prompts import (
    PromptLoadError,
    TutorPrompt,
    build_repair_prompt,
    build_review_summary_prompt,
)
from algolens.tutor_agent import (
    DeepSeekClientError,
    ModelTier,
    model_tier_for_thinking_mode,
)
from algolens.validators import (
    AgentOutputValidationError,
    validate_review_summary,
)

SAME_PROBLEM_LIMIT = 2
SAME_TAG_LIMIT = 3
RECENT_ERROR_TYPE_LIMIT = 3
TOTAL_MEMORY_LIMIT = 8
RECENT_MEMORY_DAYS = 30


class TutorCompletionClient(Protocol):
    """Provider method needed to generate one final candidate diagnosis."""

    def complete(
        self,
        prompt: TutorPrompt,
        *,
        model_tier: ModelTier = "fast",
    ) -> DeepSeekCallResult:
        """Return one raw model result without persisting it."""
        ...


class MemoryServiceError(RuntimeError):
    """Base class for safe, user-actionable memory workflow failures."""


class MemoryReviewError(MemoryServiceError):
    """Raised when a review cannot be completed into candidate memory."""


class MemoryProviderError(MemoryServiceError):
    """Raised when the model provider cannot generate the final diagnosis."""


class MemoryOutputValidationError(MemoryServiceError):
    """Raised after both final-diagnosis outputs fail validation."""

    def __init__(self, errors: Sequence[str]) -> None:
        self.errors = tuple(errors)
        super().__init__(
            "模型连续两次返回无效诊断，"
            "复盘仍保持进行中，请补充信息后重试。"
        )


class MemoryPersistenceError(MemoryServiceError):
    """Raised when candidate or feedback data cannot be saved atomically."""


class MemoryFeedbackError(MemoryServiceError):
    """Raised when feedback targets a missing or already handled candidate."""


class MemoryService:
    """Generate inactive candidates and activate only explicit user judgments."""

    def __init__(
        self,
        database_path: str | Path,
        client: TutorCompletionClient | None = None,
        *,
        owner_profile_id: int | None = None,
        now: Callable[[], datetime] | None = None,
        prompt_dir: str | Path | None = None,
    ) -> None:
        self._database_path = Path(database_path)
        self._client = client
        self._owner_profile_id = owner_profile_id
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._prompt_dir = prompt_dir

    def complete_review(
        self,
        session_id: int,
    ) -> ReviewCompletionResult:
        """Generate, validate, and save one candidate while completing a review."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        client = self._require_client()
        session, messages = self._load_active_context(session_id)
        model_tier = model_tier_for_thinking_mode(session.thinking_mode)
        try:
            prompt = build_review_summary_prompt(
                session,
                messages,
                prompt_dir=self._prompt_dir,
            )
        except (PromptLoadError, TypeError, ValueError) as exc:
            raise MemoryReviewError(
                "无法构建结束复盘所需的上下文，"
                "请检查本地 Prompt 文件后重试。"
            ) from exc

        first_call = self._call_provider(client, prompt, model_tier)
        try:
            output = validate_review_summary(
                first_call.raw_output,
                source_line_count=len(session.source_code.splitlines()),
            )
        except AgentOutputValidationError as first_error:
            self._save_failed_run(
                session.id,
                first_call,
                "retried",
                first_error.errors,
                learning_pace=session.learning_pace,
                thinking_mode=session.thinking_mode,
            )
            repair_prompt = build_repair_prompt(
                prompt,
                first_call.raw_output,
                first_error.errors,
            )
            second_call = self._call_provider(client, repair_prompt, model_tier)
            try:
                output = validate_review_summary(
                    second_call.raw_output,
                    source_line_count=len(session.source_code.splitlines()),
                )
            except AgentOutputValidationError as second_error:
                self._save_failed_run(
                    session.id,
                    second_call,
                    "failed",
                    second_error.errors,
                    learning_pace=session.learning_pace,
                    thinking_mode=session.thinking_mode,
                )
                raise MemoryOutputValidationError(
                    second_error.errors
                ) from second_error
            return self._save_completion(
                session,
                second_call,
                output,
                repaired=True,
            )

        return self._save_completion(
            session,
            first_call,
            output,
            repaired=False,
        )

    def load_latest_candidate(self, profile_id: int) -> ReviewError | None:
        """Restore the newest candidate still waiting for the user's decision."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return ReviewErrorRepository(
                connection
            ).get_latest_candidate_for_profile(profile_id)
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法读取待确认错因，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def list_active_errors(self, profile_id: int) -> tuple[ReviewError, ...]:
        """Return only confirmed or user-edited diagnoses for active memory."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return ReviewErrorRepository(connection).list_active_for_profile(
                profile_id
            )
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法读取已确认错因，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def list_active_memory_records(
        self,
        profile_id: int,
    ) -> tuple[ReviewMemoryRecord, ...]:
        """Return active diagnoses with safe source details for the profile UI."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        self._prepare_database()
        connection = self._connect()
        try:
            return ReviewErrorRepository(
                connection
            ).list_active_memory_records(profile_id)
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法读取错因来源，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def retrieve_relevant_memories(
        self,
        session_id: int,
    ) -> MemoryRetrievalResult:
        """Select bounded confirmed memory by problem, tags, and recent type."""
        if session_id <= 0:
            raise ValueError("session_id must be positive")
        self._prepare_database()
        connection = self._connect()
        try:
            session = ReviewSessionRepository(connection).get(session_id)
            if session is None:
                raise MemoryReviewError("复盘会话不存在，无法检索历史记忆。")
            self._assert_profile_owned(session.profile_id)
            records = ReviewErrorRepository(
                connection
            ).list_active_memory_records(session.profile_id)
            current_tags = (
                ProblemRepository(connection).get_tags(session.problem_id)
                if session.problem_id is not None
                else ()
            )
        except MemoryServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法读取相关历史记忆，请检查本地数据。"
            ) from exc
        finally:
            connection.close()
        return self._select_relevant_memories(
            session,
            current_tags,
            records,
        )

    def build_error_profile(self, profile_id: int) -> ErrorProfileSnapshot:
        """Aggregate confirmed local errors into a traceable personal profile."""
        if profile_id <= 0:
            raise ValueError("profile_id must be positive")
        self._assert_profile_owned(profile_id)
        return calculate_error_profile(
            self.list_active_errors(profile_id),
            now=self._get_utc_now(),
        )

    def confirm_candidate(self, error_id: int) -> ReviewError:
        """Activate an unchanged model candidate after explicit confirmation."""
        return self._set_candidate_status(error_id, "confirmed")

    def reject_candidate(
        self,
        error_id: int,
        *,
        user_note: str | None = None,
    ) -> ReviewError:
        """Keep a rejected diagnosis for evaluation but exclude it from memory."""
        normalized_note = user_note.strip() if user_note else None
        if normalized_note is not None and len(normalized_note) > 2_000:
            raise MemoryFeedbackError("否定说明不能超过 2000 个字符。")
        return self._set_candidate_status(
            error_id,
            "rejected",
            user_note=normalized_note,
        )

    def edit_candidate(
        self,
        error_id: int,
        *,
        error_type: ReviewErrorType,
        summary: str,
    ) -> ReviewError:
        """Save the user's corrected type and summary as active memory."""
        if error_id <= 0:
            raise ValueError("error_id must be positive")
        try:
            edit = ReviewErrorEdit(
                error_type=error_type,
                summary=summary,
            )
        except ValidationError as exc:
            raise MemoryFeedbackError(
                "修改后的错因无效，请选择错误类型并填写简短说明。"
            ) from exc

        self._prepare_database()
        connection = self._connect()
        try:
            repository = ReviewErrorRepository(connection)
            self._require_candidate(repository, error_id)
            with connection:
                return repository.apply_user_edit(
                    error_id,
                    edit,
                    self._get_utc_now(),
                )
        except MemoryFeedbackError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法保存修改后的错因，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def _set_candidate_status(
        self,
        error_id: int,
        status: ReviewErrorStatus,
        *,
        user_note: str | None = None,
    ) -> ReviewError:
        if error_id <= 0:
            raise ValueError("error_id must be positive")
        if status not in {"confirmed", "rejected"}:
            raise ValueError("candidate status must be confirmed or rejected")
        self._prepare_database()
        connection = self._connect()
        try:
            repository = ReviewErrorRepository(connection)
            self._require_candidate(repository, error_id)
            with connection:
                return repository.update_user_status(
                    error_id,
                    status,
                    self._get_utc_now(),
                    user_note=user_note,
                )
        except MemoryFeedbackError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法保存你的错因反馈，本次更改已回滚。"
            ) from exc
        finally:
            connection.close()

    def _select_relevant_memories(
        self,
        session: ReviewSession,
        current_tags: tuple[str, ...],
        records: tuple[ReviewMemoryRecord, ...],
    ) -> MemoryRetrievalResult:
        eligible = tuple(
            record
            for record in records
            if record.error.session_id != session.id
            and record.error.confirmed_at is not None
        )
        same_problem_records = tuple(
            record
            for record in eligible
            if self._is_same_problem(session, record)
        )
        selected: list[RelevantMemory] = [
            self._to_relevant_memory(record, "same_problem")
            for record in same_problem_records[:SAME_PROBLEM_LIMIT]
        ]

        same_problem_ids = {record.error.id for record in same_problem_records}
        current_tag_set = set(current_tags)
        same_tag_records = tuple(
            record
            for record in eligible
            if record.error.id not in same_problem_ids
            and current_tag_set.intersection(record.problem_tags)
        )
        for record in same_tag_records[:SAME_TAG_LIMIT]:
            matched_tags = tuple(
                sorted(current_tag_set.intersection(record.problem_tags))
            )
            selected.append(
                self._to_relevant_memory(
                    record,
                    "same_tag",
                    matched_tags=matched_tags,
                )
            )

        higher_priority_ids = same_problem_ids | {
            record.error.id for record in same_tag_records
        }
        cutoff = self._get_utc_now() - timedelta(days=RECENT_MEMORY_DAYS)
        recent_records = tuple(
            record
            for record in eligible
            if record.error.id not in higher_priority_ids
            and record.error.confirmed_at is not None
            and record.error.confirmed_at >= cutoff
        )
        error_type_counts = Counter(
            record.error.error_type for record in recent_records
        )
        latest_by_type = {
            error_type: max(
                record.error.confirmed_at
                for record in recent_records
                if record.error.error_type == error_type
                and record.error.confirmed_at is not None
            )
            for error_type in error_type_counts
        }
        ranked_types = sorted(
            error_type_counts,
            key=lambda error_type: (
                -error_type_counts[error_type],
                -latest_by_type[error_type].timestamp(),
                error_type,
            ),
        )[:RECENT_ERROR_TYPE_LIMIT]
        for error_type in ranked_types:
            record = next(
                item
                for item in recent_records
                if item.error.error_type == error_type
            )
            selected.append(
                self._to_relevant_memory(
                    record,
                    "recent_error_type",
                    occurrence_count=error_type_counts[error_type],
                )
            )

        return MemoryRetrievalResult(
            memories=tuple(selected[:TOTAL_MEMORY_LIMIT])
        )

    @staticmethod
    def _is_same_problem(
        session: ReviewSession,
        record: ReviewMemoryRecord,
    ) -> bool:
        if session.problem_id is not None and record.problem_id is not None:
            return session.problem_id == record.problem_id
        return MemoryService._normalize_problem_ref(
            session.problem_ref
        ) == MemoryService._normalize_problem_ref(record.problem_ref)

    @staticmethod
    def _normalize_problem_ref(problem_ref: str) -> str:
        return " ".join(problem_ref.casefold().split())

    @staticmethod
    def _to_relevant_memory(
        record: ReviewMemoryRecord,
        relevance: str,
        *,
        matched_tags: tuple[str, ...] = (),
        occurrence_count: int = 1,
    ) -> RelevantMemory:
        confirmed_at = record.error.confirmed_at
        if confirmed_at is None:
            raise ValueError("active memory must have a confirmation time")
        if record.error.user_status not in {"confirmed", "edited"}:
            raise ValueError("inactive diagnoses cannot become relevant memory")
        return RelevantMemory(
            error_id=record.error.id,
            session_id=record.error.session_id,
            relevance=relevance,
            error_type=record.error.error_type,
            summary=record.error.summary,
            problem_ref=record.problem_ref,
            user_status=record.error.user_status,
            confirmed_at=confirmed_at,
            matched_tags=matched_tags,
            occurrence_count=occurrence_count,
        )

    def _load_active_context(
        self,
        session_id: int,
    ) -> tuple[ReviewSession, tuple[ReviewMessage, ...]]:
        self._prepare_database()
        connection = self._connect()
        try:
            session = ReviewSessionRepository(connection).get(session_id)
            if session is None:
                raise MemoryReviewError("复盘会话不存在，请重新选择题目。")
            self._assert_profile_owned(session.profile_id)
            if session.status != "active":
                raise MemoryReviewError("该复盘已经结束，不能重复生成候选错因。")
            messages = ReviewMessageRepository(connection).list_for_session(
                session_id
            )
            return session, messages
        except MemoryServiceError:
            raise
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法读取复盘记录，请刷新页面后重试。"
            ) from exc
        finally:
            connection.close()

    def _save_completion(
        self,
        session: ReviewSession,
        call: DeepSeekCallResult,
        output: ReviewSummaryOutput,
        *,
        repaired: bool,
    ) -> ReviewCompletionResult:
        parsed_output = output.model_dump(mode="json")
        run_draft = self._build_run_draft(
            session.id,
            call,
            status="passed",
            parsed_output=parsed_output,
            learning_pace=session.learning_pace,
            thinking_mode=session.thinking_mode,
        )
        candidate_draft = ReviewErrorDraft(
            error_type=output.primary_error,
            summary=output.summary,
            evidence=output.evidence,
            confidence=output.confidence,
        )
        timestamp = self._get_utc_now()
        connection = self._connect()
        try:
            with connection:
                AgentRunRepository(connection).create(run_draft, timestamp)
                candidate = ReviewErrorRepository(connection).create_candidate(
                    session.id,
                    candidate_draft,
                    timestamp,
                )
                completed = ReviewSessionRepository(connection).update_state(
                    session.id,
                    ReviewSessionState(
                        current_stage=session.current_stage,
                        hint_level=session.hint_level,
                        stuck_count=session.stuck_count,
                        status="completed",
                    ),
                    timestamp,
                )
                ReviewMessageRepository(connection).create(
                    session.id,
                    ReviewMessageDraft(
                        role="system_event",
                        content="复盘已结束，候选错因已生成，等待你确认。",
                        structured_data={
                            "action": "complete",
                            "candidate_error_id": candidate.id,
                        },
                    ),
                    timestamp,
                )
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法保存候选错因，复盘仍保持进行中。"
            ) from exc
        finally:
            connection.close()
        return ReviewCompletionResult(
            session=completed,
            candidate=candidate,
            output=output,
            repaired=repaired,
        )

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
        connection = self._connect()
        try:
            with connection:
                AgentRunRepository(connection).create(
                    draft,
                    self._get_utc_now(),
                )
        except (DatabaseError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法保存诊断校验记录，请检查数据库权限。"
            ) from exc
        finally:
            connection.close()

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

    def _require_candidate(
        self,
        repository: ReviewErrorRepository,
        error_id: int,
    ) -> ReviewError:
        candidate = repository.get(error_id, self._owner_profile_id)
        if candidate is None:
            raise MemoryFeedbackError("候选错因不存在，请刷新页面。")
        if candidate.user_status != "candidate":
            raise MemoryFeedbackError("该候选错因已经处理，无需重复提交。")
        return candidate

    @staticmethod
    def _call_provider(
        client: TutorCompletionClient,
        prompt: TutorPrompt,
        model_tier: ModelTier,
    ) -> DeepSeekCallResult:
        try:
            return client.complete(prompt, model_tier=model_tier)
        except DeepSeekClientError as exc:
            raise MemoryProviderError(
                "暂时无法连接模型服务，复盘尚未结束，请稍后重试。"
            ) from exc

    def _require_client(self) -> TutorCompletionClient:
        if self._client is None:
            raise MemoryProviderError(
                "当前未配置用于生成候选错因的模型客户端。"
            )
        return self._client

    def _prepare_database(self) -> None:
        try:
            initialize_database(self._database_path)
        except DatabaseError as exc:
            raise MemoryPersistenceError(
                "无法初始化本地错因数据，请检查数据库路径和权限。"
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        try:
            return connect_database(self._database_path)
        except (DatabaseError, OSError, sqlite3.Error) as exc:
            raise MemoryPersistenceError(
                "无法打开本地错因数据，请检查数据库路径和权限。"
            ) from exc

    def _get_utc_now(self) -> datetime:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("memory service clock must be timezone-aware")
        return now.astimezone(timezone.utc)

    def _assert_profile_owned(self, profile_id: int) -> None:
        if (
            self._owner_profile_id is not None
            and profile_id != self._owner_profile_id
        ):
            raise MemoryReviewError("复盘记录不存在。")
