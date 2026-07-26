"""Shared Pydantic models and typed domain values.

This module owns stable request/response contracts, including the Agent review
schema and constrained error categories.
"""

import base64
import binascii
from collections.abc import Mapping
from datetime import date, datetime
from typing import Literal, TypeAlias
from urllib.parse import quote

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)


_MAX_SOURCE_CHARS = 50_000
_MAX_SOURCE_BASE64_CHARS = 4 * ((_MAX_SOURCE_CHARS + 2) // 3)


class DatabaseInitializationResult(BaseModel):
    """Result returned after checking and migrating the local database."""

    schema_version: int = Field(ge=0)
    applied_versions: tuple[int, ...] = ()


class CodeforcesModel(BaseModel):
    """Base model for validated Codeforces API objects."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")


class CodeforcesUser(CodeforcesModel):
    """Codeforces profile fields used by AlgoLens."""

    handle: str = Field(min_length=1)
    rating: int | None = None
    max_rating: int | None = Field(default=None, alias="maxRating")


class CodeforcesProblem(CodeforcesModel):
    """A validated Codeforces problem reference."""

    contest_id: int = Field(alias="contestId")
    index: str = Field(min_length=1)
    name: str = Field(min_length=1)
    rating: int | None = None
    tags: list[str] = Field(default_factory=list)


class CodeforcesProblemStatistics(CodeforcesModel):
    """Public solved-count statistics for a Codeforces problem."""

    contest_id: int = Field(alias="contestId")
    index: str = Field(min_length=1)
    solved_count: int = Field(alias="solvedCount", ge=0)


class CodeforcesProblemset(CodeforcesModel):
    """Validated result returned by ``problemset.problems``."""

    problems: list[CodeforcesProblem]
    problem_statistics: list[CodeforcesProblemStatistics] = Field(
        alias="problemStatistics"
    )


ContestPhase: TypeAlias = Literal[
    "BEFORE",
    "CODING",
    "PENDING_SYSTEM_TEST",
    "SYSTEM_TEST",
    "FINISHED",
]


class CodeforcesContest(CodeforcesModel):
    """Public regular-contest facts used to block in-contest imports."""

    id: int = Field(gt=0)
    name: str = Field(min_length=1)
    type: Literal["CF", "IOI", "ICPC"]
    phase: ContestPhase
    duration_seconds: int = Field(alias="durationSeconds", gt=0)


class CodeforcesProblemReference(BaseModel):
    """A validated regular Codeforces problem identity parsed from a URL."""

    contest_id: int = Field(gt=0)
    problem_index: str = Field(pattern=r"^[A-Z][A-Z0-9]*$")

    @property
    def canonical_url(self) -> str:
        """Build the only page URL the restricted HTML client may request."""
        return (
            "https://codeforces.com/contest/"
            f"{self.contest_id}/problem/{self.problem_index}"
        )


class ProblemSample(BaseModel):
    """One cleaned input/output pair from a public problem statement."""

    input_text: str = Field(min_length=1, max_length=20_000)
    output_text: str = Field(min_length=1, max_length=20_000)


class ImportedProblemStatement(BaseModel):
    """Cleaned public statement shown for user review before persistence."""

    contest_id: int = Field(gt=0)
    problem_index: str = Field(pattern=r"^[A-Z][A-Z0-9]*$")
    source_url: str = Field(min_length=1, max_length=500)
    title: str = Field(min_length=1, max_length=500)
    statement_text: str = Field(min_length=1, max_length=50_000)
    constraints_text: str = Field(min_length=1, max_length=10_000)
    input_text: str = Field(min_length=1, max_length=20_000)
    output_text: str = Field(min_length=1, max_length=20_000)
    samples: tuple[ProblemSample, ...] = Field(default=(), max_length=20)

    @property
    def problem_ref(self) -> str:
        """Return the same compact reference used by review sessions."""
        return f"Codeforces {self.contest_id}{self.problem_index}"


class CodeforcesMember(CodeforcesModel):
    """One account listed as a submission author by Codeforces."""

    handle: str = Field(min_length=1)


class CodeforcesParty(CodeforcesModel):
    """Submission author metadata needed for contest/practice analysis."""

    participant_type: str | None = Field(default=None, alias="participantType")
    members: list[CodeforcesMember] = Field(default_factory=list)


class CodeforcesSubmission(CodeforcesModel):
    """A validated public Codeforces submission."""

    id: int
    creation_time_seconds: int = Field(alias="creationTimeSeconds", ge=0)
    problem: CodeforcesProblem
    author: CodeforcesParty | None = None
    verdict: str | None = None
    programming_language: str | None = Field(default=None, alias="programmingLanguage")
    passed_test_count: int | None = Field(default=None, alias="passedTestCount", ge=0)
    time_consumed_millis: int | None = Field(
        default=None, alias="timeConsumedMillis", ge=0
    )
    memory_consumed_bytes: int | None = Field(
        default=None, alias="memoryConsumedBytes", ge=0
    )
    source_code: str | None = Field(
        default=None,
        alias="source",
        min_length=1,
        max_length=_MAX_SOURCE_CHARS,
    )

    @model_validator(mode="before")
    @classmethod
    def decode_current_source_field(cls, value: object) -> object:
        """Decode the current Codeforces ``sourceBase64`` response field."""
        if not isinstance(value, Mapping) or "sourceBase64" not in value:
            return value
        encoded_source = value["sourceBase64"]
        normalized = dict(value)
        if encoded_source is None or encoded_source == "":
            normalized["source"] = None
            return normalized
        if (
            not isinstance(encoded_source, str)
            or len(encoded_source) > _MAX_SOURCE_BASE64_CHARS
        ):
            raise ValueError("sourceBase64 is not a bounded string")
        try:
            source_bytes = base64.b64decode(encoded_source, validate=True)
            normalized["source"] = source_bytes.decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise ValueError("sourceBase64 is not valid UTF-8 Base64") from exc
        return normalized

    @field_validator("source_code", mode="before")
    @classmethod
    def empty_source_is_absent(cls, value: object) -> object:
        """Normalize an empty API source field without altering real code text."""
        if isinstance(value, str) and not value.strip():
            return None
        return value


class SubmissionSyncResult(BaseModel):
    """Summary of one completed Codeforces submission synchronization."""

    profile_id: int = Field(gt=0)
    handle: str = Field(min_length=1)
    fetched_submissions: int = Field(ge=0)
    inserted_submissions: int = Field(ge=0)
    source_submissions: int = Field(default=0, ge=0)
    synced_at: datetime


class SubmissionReviewSource(BaseModel):
    """One authenticated local submission safe to offer for review prefill."""

    submission_id: int = Field(gt=0)
    problem_id: int = Field(gt=0)
    contest_id: int = Field(gt=0)
    problem_index: str = Field(min_length=1)
    problem_name: str = Field(min_length=1)
    verdict: str | None = None
    source_code: str = Field(min_length=1, max_length=50_000)
    submitted_at: datetime

    @property
    def problem_ref(self) -> str:
        """Return a deterministic human-readable Codeforces problem reference."""
        return f"Codeforces {self.contest_id}{self.problem_index}"


class ProblemsetCacheResult(BaseModel):
    """A problemset returned from a fresh local cache or a completed refresh."""

    problemset: CodeforcesProblemset
    refreshed_at: datetime
    from_cache: bool


class AnalyticsSubmission(BaseModel):
    """One normalized submission used as input for deterministic statistics."""

    submission_id: int = Field(gt=0)
    contest_id: int = Field(gt=0)
    problem_index: str = Field(min_length=1)
    problem_name: str = Field(min_length=1)
    verdict: str | None = None
    rating: int | None = Field(default=None, ge=0)
    tags: tuple[str, ...] = ()
    submitted_at: datetime


class DifficultyStatistics(BaseModel):
    """Distinct-problem counts for one Codeforces rating, or unrated problems."""

    rating: int | None = Field(default=None, ge=0)
    attempted_problem_count: int = Field(ge=0)
    solved_problem_count: int = Field(ge=0)


class TagStatistics(BaseModel):
    """Distinct-problem attempt and solve counts for one problem tag."""

    tag: str = Field(min_length=1)
    attempted_problem_count: int = Field(ge=0)
    solved_problem_count: int = Field(ge=0)


class TrainingStatistics(BaseModel):
    """Deterministic aggregate statistics derived from one user's submissions."""

    submission_count: int = Field(ge=0)
    accepted_submission_count: int = Field(ge=0)
    wrong_answer_count: int = Field(ge=0)
    solved_problem_count: int = Field(ge=0)
    recent_submissions: tuple[AnalyticsSubmission, ...] = ()
    difficulty_statistics: tuple[DifficultyStatistics, ...] = ()
    tag_statistics: tuple[TagStatistics, ...] = ()


class ProblemAttemptSummary(BaseModel):
    """One problem's aggregated submission history and an explainable reason."""

    contest_id: int = Field(gt=0)
    problem_index: str = Field(min_length=1)
    problem_name: str = Field(min_length=1)
    rating: int | None = Field(default=None, ge=0)
    tags: tuple[str, ...] = ()
    submission_count: int = Field(ge=1)
    wrong_answer_count: int = Field(ge=0)
    is_solved: bool
    latest_submitted_at: datetime
    reason: str = Field(min_length=1)


class TagWeaknessAssessment(BaseModel):
    """Evidence-backed weak-tag status for a single Codeforces tag."""

    tag: str = Field(min_length=1)
    attempted_problem_count: int = Field(ge=0)
    solved_problem_count: int = Field(ge=0)
    solve_rate: float = Field(ge=0.0, le=1.0)
    status: Literal["weak", "insufficient_sample", "not_weak"]
    reason: str = Field(min_length=1)


class TrainingFocusAnalysis(BaseModel):
    """Deterministic upsolve and weak-tag findings for one submission history."""

    pending_problems: tuple[ProblemAttemptSummary, ...] = ()
    repeated_wrong_answer_problems: tuple[ProblemAttemptSummary, ...] = ()
    tag_assessments: tuple[TagWeaknessAssessment, ...] = ()

    @property
    def weak_tags(self) -> tuple[TagWeaknessAssessment, ...]:
        """Return only assessments backed by enough evidence to call them weak."""
        return tuple(item for item in self.tag_assessments if item.status == "weak")


class RecommendationProblem(BaseModel):
    """A normalized problem candidate with fields needed for deterministic ranking."""

    contest_id: int = Field(gt=0)
    problem_index: str = Field(min_length=1)
    name: str = Field(min_length=1)
    rating: int | None = Field(default=None, ge=0)
    tags: tuple[str, ...] = ()
    solved_count: int | None = Field(default=None, ge=0)

    @property
    def codeforces_url(self) -> str:
        """Build the public Codeforces URL from this validated problem identity."""
        problem_index = quote(self.problem_index, safe="")
        return (
            f"https://codeforces.com/contest/{self.contest_id}"
            f"/problem/{problem_index}"
        )


class DailyPlanItem(BaseModel):
    """One explainable recommended task in a daily training plan."""

    task_type: Literal["upsolve", "weak_tag", "stretch"]
    problem: RecommendationProblem
    reason: str = Field(min_length=1)
    score: float = Field(ge=0.0, le=100.0)


class DailyTrainingPlan(BaseModel):
    """A deterministic daily plan with at most one item of each task type."""

    plan_date: date
    items: tuple[DailyPlanItem, ...] = ()
    notices: tuple[str, ...] = ()


class DashboardProfile(BaseModel):
    """The synced profile fields displayed at the top of the dashboard."""

    id: int = Field(gt=0)
    cf_handle: str = Field(min_length=1)
    current_rating: int | None = None
    last_synced_at: datetime | None = None


class SavedDailyPlanItem(BaseModel):
    """One persisted daily-plan task with its user-controlled completion state."""

    id: int = Field(gt=0)
    task_type: Literal["upsolve", "weak_tag", "stretch", "review"]
    problem: RecommendationProblem | None = None
    reason: str = Field(min_length=1)
    status: Literal["pending", "started", "completed", "skipped"]
    completed_at: datetime | None = None

    @property
    def codeforces_url(self) -> str | None:
        """Return a safe navigation target only while the problem still exists."""
        if self.problem is None:
            return None
        return self.problem.codeforces_url


class DashboardSnapshot(BaseModel):
    """All deterministic data needed by the dashboard and today-training views."""

    profile: DashboardProfile
    statistics: TrainingStatistics
    training_focus: TrainingFocusAnalysis
    daily_plan_items: tuple[SavedDailyPlanItem, ...] = ()


ReviewSessionStatus: TypeAlias = Literal["active", "completed", "abandoned"]
LearningPace: TypeAlias = Literal["guided", "fast_locate", "deep_diagnosis"]
ThinkingMode: TypeAlias = Literal["fast", "deep"]
ReviewMessageRole: TypeAlias = Literal["user", "assistant", "system_event"]
ReviewAction: TypeAlias = Literal[
    "answer",
    "more_hint",
    "different_angle",
    "stuck",
    "unlock_pseudocode",
]
ReviewErrorStatus: TypeAlias = Literal[
    "candidate", "confirmed", "rejected", "edited"
]
MemoryRelevance: TypeAlias = Literal[
    "same_problem", "same_tag", "recent_error_type"
]
ErrorTrendDirection: TypeAlias = Literal[
    "increasing", "stable", "decreasing"
]
ReviewErrorType: TypeAlias = Literal[
    "读题错误",
    "算法选择错误",
    "正确性问题",
    "边界条件",
    "下标错误",
    "初始化错误",
    "整型溢出",
    "时间复杂度",
    "普通实现错误",
    "信息不足",
]
REVIEW_ERROR_TYPE_ALIASES: dict[str, ReviewErrorType] = {
    "题目理解错误": "读题错误",
    "算法设计错误": "算法选择错误",
}

AgentValidationStatus: TypeAlias = Literal["passed", "failed", "retried"]


class ReviewSessionDraft(BaseModel):
    """Validated user input required to begin one guided review."""

    problem_id: int | None = Field(default=None, gt=0)
    problem_ref: str = Field(min_length=1, max_length=500)
    statement_text: str = Field(min_length=1, max_length=50_000)
    constraints_text: str = Field(min_length=1, max_length=10_000)
    source_code: str = Field(min_length=1, max_length=50_000)
    initial_approach: str = Field(min_length=1, max_length=10_000)
    verdict: str | None = Field(default=None, max_length=100)
    learning_pace: LearningPace = "guided"
    thinking_mode: ThinkingMode = "fast"


class ReviewSessionState(BaseModel):
    """Mutable progress fields for a persisted review session."""

    current_stage: str = Field(default="理解题意", min_length=1)
    hint_level: int = Field(default=0, ge=0, le=4)
    stuck_count: int = Field(default=0, ge=0)
    status: ReviewSessionStatus = "active"


class ReviewSession(ReviewSessionDraft, ReviewSessionState):
    """A complete review session restored from local SQLite storage."""

    id: int = Field(gt=0)
    profile_id: int = Field(gt=0)
    created_at: datetime
    updated_at: datetime


class ReviewMessageDraft(BaseModel):
    """Validated content appended to a review conversation."""

    role: ReviewMessageRole
    content: str = Field(min_length=1)
    structured_data: dict[str, JsonValue] | None = None


class ReviewMessage(ReviewMessageDraft):
    """One persisted conversation message in display order."""

    id: int = Field(gt=0)
    session_id: int = Field(gt=0)
    created_at: datetime


class ReviewPageState(BaseModel):
    """Persisted session and messages required to render the review page."""

    session: ReviewSession
    messages: tuple[ReviewMessage, ...]
    pseudocode_unlocked: bool = False


class ReviewActionResult(BaseModel):
    """Saved page action plus the hint boundary for the following model call."""

    session: ReviewSession
    message: ReviewMessage
    hint_increase_limit: Literal[0, 1]
    pseudocode_unlocked: bool = False


class ReviewErrorEvidence(BaseModel):
    """A source-code line and reason supporting one candidate diagnosis."""

    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True
    )

    line: int = Field(gt=0)
    reason: str = Field(min_length=1)


class TutorTurnOutput(BaseModel):
    """Minimal transport envelope for one autonomous Tutor reply."""

    model_config = ConfigDict(
        extra="ignore", strict=True, str_strip_whitespace=True
    )

    response: str = Field(min_length=1, max_length=20_000)

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_tutor_envelope(cls, value: object) -> object:
        """Convert saved v1-v3 replies without imposing their old framework."""
        if not isinstance(value, Mapping) or "response" in value:
            return value
        assessment = value.get("assessment")
        next_question = value.get("next_question")
        parts = tuple(
            part.strip()
            for part in (assessment, next_question)
            if isinstance(part, str) and part.strip()
        )
        if not parts:
            return value
        normalized = dict(value)
        normalized["response"] = "\n\n".join(parts)
        return normalized


class ReviewSummaryOutput(BaseModel):
    """Strict end-of-review diagnosis before it becomes candidate memory."""

    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True
    )

    summary: str = Field(min_length=1)
    primary_error: ReviewErrorType
    secondary_errors: tuple[ReviewErrorType, ...] = Field(max_length=2)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: tuple[ReviewErrorEvidence, ...]
    reflection_questions: tuple[str, ...] = Field(min_length=1, max_length=3)
    next_action: str = Field(min_length=1)

    @field_validator("primary_error", mode="before")
    @classmethod
    def normalize_primary_error_alias(cls, value: object) -> object:
        """Map a common model synonym to the primary product enum."""
        if not isinstance(value, str):
            return value
        return REVIEW_ERROR_TYPE_ALIASES.get(value, value)

    @field_validator("secondary_errors", mode="before")
    @classmethod
    def normalize_secondary_error_aliases(cls, value: object) -> object:
        """Map aliases while preserving strict tuple validation."""
        if not isinstance(value, (list, tuple)):
            return value
        return tuple(
            REVIEW_ERROR_TYPE_ALIASES.get(item, item)
            if isinstance(item, str)
            else item
            for item in value
        )


class ReviewTurnResult(BaseModel):
    """A validated guided turn after its message and state are persisted."""

    session: ReviewSession
    assistant_message: ReviewMessage
    output: TutorTurnOutput
    repaired: bool


class ReviewErrorDraft(BaseModel):
    """Validated Agent diagnosis before the user accepts or rejects it."""

    error_type: ReviewErrorType
    summary: str = Field(min_length=1)
    evidence: tuple[ReviewErrorEvidence, ...] = ()
    confidence: float = Field(ge=0.0, le=1.0)


class ReviewError(ReviewErrorDraft):
    """A persisted diagnosis with an explicit user-controlled status."""

    id: int = Field(gt=0)
    session_id: int = Field(gt=0)
    user_status: ReviewErrorStatus
    user_note: str | None = None
    created_at: datetime
    confirmed_at: datetime | None = None


class ReviewMemoryRecord(BaseModel):
    """One active error joined with the minimum source context for retrieval."""

    error: ReviewError
    problem_id: int | None = Field(default=None, gt=0)
    problem_ref: str = Field(min_length=1)
    problem_tags: tuple[str, ...] = ()


class RelevantMemory(BaseModel):
    """One selected, traceable memory and its deterministic match reason."""

    error_id: int = Field(gt=0)
    session_id: int = Field(gt=0)
    relevance: MemoryRelevance
    error_type: ReviewErrorType
    summary: str = Field(min_length=1)
    problem_ref: str = Field(min_length=1)
    user_status: Literal["confirmed", "edited"]
    confirmed_at: datetime
    matched_tags: tuple[str, ...] = ()
    occurrence_count: int = Field(default=1, ge=1)

    def to_prompt_summary(self) -> str:
        """Render a short hint-safe summary without source code or full history."""
        if self.relevance == "same_problem":
            reason = "同题历史"
        elif self.relevance == "same_tag":
            reason = f"同标签（{'、'.join(self.matched_tags)}）"
        else:
            reason = f"近 30 天高频错误（出现 {self.occurrence_count} 次）"
        status = "用户修改确认" if self.user_status == "edited" else "用户已确认"
        return (
            f"[{reason}] {self.error_type}：{self.summary}"
            f"（来源题目 {self.problem_ref}，{status}）"
        )


class MemoryRetrievalResult(BaseModel):
    """Bounded memories selected for one Tutor context."""

    memories: tuple[RelevantMemory, ...] = Field(default=(), max_length=8)

    def to_prompt_summaries(self) -> tuple[str, ...]:
        """Return only the compact text passed to the model prompt."""
        return tuple(memory.to_prompt_summary() for memory in self.memories)


class ErrorTypeFrequency(BaseModel):
    """One error-type count with the exact active rows supporting it."""

    error_type: ReviewErrorType
    count: int = Field(ge=1)
    source_error_ids: tuple[int, ...] = Field(min_length=1)


class ErrorTypeTrend(BaseModel):
    """A 30-day comparison whose two windows remain fully traceable."""

    error_type: ReviewErrorType
    recent_count: int = Field(ge=0)
    previous_count: int = Field(ge=0)
    change: int
    direction: ErrorTrendDirection
    recent_source_error_ids: tuple[int, ...] = ()
    previous_source_error_ids: tuple[int, ...] = ()


class ErrorCategoryBreakdown(BaseModel):
    """Algorithm-versus-implementation counts and their source rows."""

    algorithm_knowledge_count: int = Field(ge=0)
    implementation_count: int = Field(ge=0)
    other_count: int = Field(ge=0)
    algorithm_knowledge_ratio: float = Field(ge=0.0, le=1.0)
    implementation_ratio: float = Field(ge=0.0, le=1.0)
    algorithm_source_error_ids: tuple[int, ...] = ()
    implementation_source_error_ids: tuple[int, ...] = ()
    other_source_error_ids: tuple[int, ...] = ()


class PersonalChecklistItem(BaseModel):
    """One deterministic submission check backed by confirmed error rows."""

    error_type: ReviewErrorType
    text: str = Field(min_length=1)
    occurrence_count: int = Field(ge=1)
    source_error_ids: tuple[int, ...] = Field(min_length=1)


class ErrorProfileSnapshot(BaseModel):
    """A complete deterministic error profile ready for the future UI layer."""

    generated_at: datetime
    total_confirmed_errors: int = Field(ge=0)
    source_error_ids: tuple[int, ...] = ()
    frequencies: tuple[ErrorTypeFrequency, ...] = ()
    trends: tuple[ErrorTypeTrend, ...] = ()
    category_breakdown: ErrorCategoryBreakdown
    checklist: tuple[PersonalChecklistItem, ...] = ()


class ReviewErrorEdit(BaseModel):
    """The user's corrected final judgment for one candidate diagnosis."""

    model_config = ConfigDict(str_strip_whitespace=True)

    error_type: ReviewErrorType
    summary: str = Field(min_length=1, max_length=2_000)


class ReviewCompletionResult(BaseModel):
    """A completed review and its still-inactive candidate diagnosis."""

    session: ReviewSession
    candidate: ReviewError
    output: ReviewSummaryOutput
    repaired: bool


class AgentRunDraft(BaseModel):
    """Safe trace fields captured for one external model call."""

    session_id: int | None = Field(default=None, gt=0)
    model: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    input_summary: dict[str, JsonValue]
    raw_output: str | None = None
    parsed_output: dict[str, JsonValue] | None = None
    validation_status: AgentValidationStatus = "failed"
    validation_errors: tuple[str, ...] | None = None
    latency_ms: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)


class DeepSeekCallResult(BaseModel):
    """One successful provider call and the safe metadata needed for tracing."""

    model: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    raw_output: str = Field(min_length=1)
    input_summary: dict[str, JsonValue]
    latency_ms: int = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)

    def to_agent_run_draft(self, session_id: int | None) -> AgentRunDraft:
        """Convert this call into a local record awaiting output validation."""
        return AgentRunDraft(
            session_id=session_id,
            model=self.model,
            prompt_version=self.prompt_version,
            input_summary=self.input_summary,
            raw_output=self.raw_output,
            latency_ms=self.latency_ms,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
        )


class AgentRun(AgentRunDraft):
    """One persisted model-call trace without credentials or request headers."""

    id: int = Field(gt=0)
    created_at: datetime


UserStatus: TypeAlias = Literal["active", "locked", "disabled"]


class UserAccount(BaseModel):
    """One persisted AlgoLens login identity."""

    id: int = Field(gt=0)
    username: str = Field(min_length=1, max_length=100)
    username_normalized: str = Field(min_length=1, max_length=100)
    status: UserStatus
    failed_login_count: int = Field(ge=0)
    locked_until: datetime | None = None
    cf_verified_at: datetime
    last_login_at: datetime | None = None
    password_changed_at: datetime
    created_at: datetime
    updated_at: datetime


class CurrentUser(BaseModel):
    """Read-only authenticated owner context passed to Streamlit pages."""

    user_id: int = Field(gt=0)
    profile_id: int = Field(gt=0)
    username: str = Field(min_length=1, max_length=100)


class CredentialStatus(BaseModel):
    """Safe account-page credential metadata without recoverable secrets."""

    user_id: int = Field(gt=0)
    cf_configured: bool
    deepseek_configured: bool
    cf_key_suffix: str | None = Field(default=None, max_length=8)
    cf_verified_at: datetime | None = None
    deepseek_verified_at: datetime | None = None
    key_version: int = Field(ge=1)
    updated_at: datetime


class DecryptedUserCredentials(BaseModel):
    """Short-lived plaintext credentials used only to build external clients."""

    model_config = ConfigDict(frozen=True)

    cf_api_key: str = Field(min_length=1)
    cf_api_secret: str = Field(min_length=1)
    deepseek_api_key: str = Field(min_length=1)


class AuthSession(BaseModel):
    """Persisted session metadata; raw browser tokens are never included."""

    id: int = Field(gt=0)
    user_id: int = Field(gt=0)
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    idle_expires_at: datetime
    revoked_at: datetime | None = None


class IssuedAuthSession(BaseModel):
    """One newly issued browser session with its one-time raw tokens."""

    session: AuthSession
    token: str = Field(min_length=32)
    csrf_token: str = Field(min_length=32)


class RegistrationResult(BaseModel):
    """A completed account registration and initial authenticated session."""

    user: UserAccount
    profile_id: int = Field(gt=0)
    issued_session: IssuedAuthSession
