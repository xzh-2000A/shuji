"""目标、承诺、目标版本与自我发起的问题。"""
from __future__ import annotations

from enum import StrEnum
from pydantic import AwareDatetime, Field
from .common import ContractModel
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class GoalSource(StrEnum):
    SELF_INITIATED = "self_initiated"
    USER_DELEGATED = "user_delegated"
    CO_CREATED = "co_created"
    INSTITUTIONAL_COMMITMENT = "institutional_commitment"


class GoalStatus(StrEnum):
    CONSIDERING = "considering"
    IN_PROGRESS = "in_progress"
    WAITING_EXTERNAL = "waiting_external"
    BLOCKED = "blocked"
    PAUSED = "paused"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


class Goal(ContractModel):
    goal_id: Identifier
    subject_id: SubjectId
    source: GoalSource
    content: NonEmptyText
    reason: NonEmptyText
    value_refs: tuple[ShortText, ...] = Field(min_length=1)
    status: GoalStatus
    created_at: AwareDatetime
    start_at: AwareDatetime | None = None
    end_at: AwareDatetime | None = None
    due_at: AwareDatetime | None = None
    period: ShortText | None = None
    next_review_at: AwareDatetime | None = None
    priority: int = Field(default=50, ge=0, le=100)
    parent_goal_id: Identifier | None = None
    child_goal_ids: tuple[Identifier, ...] = ()
    commitment_ids: tuple[Identifier, ...] = ()
    commitment: bool = False
    related_question_ids: tuple[Identifier, ...] = ()
    related_experience_ids: tuple[Identifier, ...] = ()
    evidence_refs: tuple[Identifier, ...] = ()
    version: int = Field(default=1, ge=1)


class GoalVersion(ContractModel):
    goal_id: Identifier
    version: int = Field(ge=1)
    recorded_at: AwareDatetime
    status: GoalStatus
    content: NonEmptyText
    reason: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = ()


class GoalTransition(ContractModel):
    transition_id: Identifier
    goal_id: Identifier
    from_status: GoalStatus
    to_status: GoalStatus
    changed_at: AwareDatetime
    reason: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = ()


class Commitment(ContractModel):
    commitment_id: Identifier
    goal_id: Identifier
    subject_id: SubjectId
    promised_to: SubjectId
    description: NonEmptyText
    due_at: AwareDatetime | None = None
    status: ShortText = "active"


class SelfInitiatedQuestion(ContractModel):
    question_id: Identifier
    subject_id: SubjectId
    question: NonEmptyText
    origin_goal_ids: tuple[Identifier, ...] = Field(min_length=1)
    origin_experience_ids: tuple[Identifier, ...] = ()
    created_at: AwareDatetime
    status: ShortText = "open"
