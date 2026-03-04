"""Pydantic models for all JSON schemas used in Cloud Cabinet."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


# ── Enums ─────────────────────────────────────────────────────────────────────


class Importance(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    VERY_HIGH = "very_high"


class DirectiveType(str, Enum):
    STANDARD = "standard"
    REVISION = "revision"


class PipelineStage(str, Enum):
    INTAKE = "INTAKE"
    ANALYSIS = "ANALYSIS"
    FEEDBACK = "FEEDBACK"
    REVISION = "REVISION"
    GRADING = "GRADING"
    DELIVERY = "DELIVERY"
    COMPLETE = "COMPLETE"


class Severity(str, Enum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    SUGGESTION = "suggestion"


class FeedbackCategory(str, Enum):
    ACCURACY = "accuracy"
    COMPLETENESS = "completeness"
    CLARITY = "clarity"
    FORMATTING = "formatting"
    LOGIC = "logic"
    RISK = "risk"


class OverallAssessment(str, Enum):
    PASS = "pass"
    NEEDS_REVISION = "needs_revision"


class ClaimStatus(str, Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    CONTRADICTED = "contradicted"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class GradeResult(str, Enum):
    PASS = "pass"
    NEEDS_REVISION = "needs_revision"


class InboxMessageType(str, Enum):
    STOP = "STOP"
    UPDATE = "UPDATE"


class AgentRole(str, Enum):
    SUPERVISOR = "supervisor"
    EDITOR = "editor"
    FACT_CHECKER = "fact_checker"
    RED_TEAM = "red_team"


# ── Directive (Consultant → Scheduler) ────────────────────────────────────────


class DeliverableSpec(BaseModel):
    description: str
    format: str
    filename: str


class ConversationMessage(BaseModel):
    role: str
    content: str


class Directive(BaseModel):
    type: DirectiveType
    task_id: str | None = None
    importance: Importance
    request_summary: str
    deliverables: list[DeliverableSpec]
    constraints: list[str] = Field(default_factory=list)
    user_message_history: list[ConversationMessage] = Field(default_factory=list)
    revision_feedback: str | None = None


# ── Analyst Completion (via finish_task) ──────────────────────────────────────


class AnalystCompletion(BaseModel):
    deliverable_paths: list[str]
    working_file_paths: list[str] = Field(default_factory=list)
    summary_path: str
    checkpoint_path: str


# ── Committee Feedback ────────────────────────────────────────────────────────


class FeedbackItem(BaseModel):
    severity: Severity
    category: FeedbackCategory
    description: str
    location: str = ""
    recommendation: str = ""


class FactCheckResult(BaseModel):
    claim: str
    status: ClaimStatus
    source: str = ""
    confidence: Confidence = Confidence.MEDIUM


class CommitteeFeedback(BaseModel):
    agent: AgentRole
    overall_assessment: OverallAssessment
    items: list[FeedbackItem] = Field(default_factory=list)
    fact_check_results: list[FactCheckResult] | None = None


# ── Committee Grade ───────────────────────────────────────────────────────────


class UnresolvedItem(BaseModel):
    original_item: str
    explanation: str


class CommitteeGrade(BaseModel):
    agent: AgentRole
    result: GradeResult
    resolved_items: list[str] = Field(default_factory=list)
    unresolved_items: list[UnresolvedItem] = Field(default_factory=list)


# ── Scheduler Status Update ──────────────────────────────────────────────────


class StatusUpdate(BaseModel):
    task_id: str
    stage: PipelineStage
    message: str
    timestamp: str = Field(default_factory=lambda: datetime.utcnow().isoformat() + "Z")


# ── Inbox Message (Consultant → Scheduler) ───────────────────────────────────


class InboxMessage(BaseModel):
    type: InboxMessageType
    task_id: str
    reason: str = ""
    updated_directive: Directive | None = None


# ── Token Usage ───────────────────────────────────────────────────────────────


class TokenUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


# ── Task State (persisted to state.json) ──────────────────────────────────────


class FeedbackRound(BaseModel):
    round: int
    supervisor: CommitteeFeedback | None = None
    editor: CommitteeFeedback | None = None
    fact_checker: CommitteeFeedback | None = None
    red_team: CommitteeFeedback | None = None


class TaskState(BaseModel):
    task_id: str
    stage: PipelineStage = PipelineStage.INTAKE
    importance: Importance = Importance.NORMAL
    effort: str = "high"
    revision_round: int = 0
    max_rounds: int = 2
    directive: Directive | None = None
    analyst_checkpoint: dict[str, Any] | None = None
    work_summary: str = ""
    deliverable_paths: list[str] = Field(default_factory=list)
    working_file_paths: list[str] = Field(default_factory=list)
    feedback_history: list[FeedbackRound] = Field(default_factory=list)
    committee_passes: dict[str, bool] = Field(default_factory=dict)
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    stopped: bool = False
    error: str | None = None
