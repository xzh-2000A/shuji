"""注意、认知审议、候选、决定与反思记录。"""
from __future__ import annotations

from enum import StrEnum
from pydantic import AwareDatetime, Field, model_validator
from .common import ContractModel, CognitiveStatus
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class AttentionOutcome(StrEnum):
    SELECTED = "selected"
    DROPPED_BUDGET = "dropped_budget"
    DROPPED_LOW_RELEVANCE = "dropped_low_relevance"
    DROPPED_DISCLOSED_UNRECALLABLE = "dropped_unavailable"
    DEFERRED = "deferred"


class AttentionSelection(ContractModel):
    selection_id: Identifier
    subject_id: SubjectId
    decided_at: AwareDatetime
    active_goal_ids: tuple[Identifier, ...] = ()
    selected_memory_ids: tuple[Identifier, ...] = ()
    selected_event_ids: tuple[Identifier, ...] = ()
    considered_refs: tuple[Identifier, ...] = ()
    dropped_refs: tuple[Identifier, ...] = ()
    dropped_reasons: dict[Identifier, AttentionOutcome] = {}
    budget_tokens: int | None = Field(default=None, gt=0)
    used_tokens: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _explained_drops(self) -> "AttentionSelection":
        missing = [ref for ref in self.dropped_refs if ref not in self.dropped_reasons]
        if missing:
            raise ValueError(f"被忽略项必须显式记录原因：{missing[:3]}")
        return self


class Option(ContractModel):
    option_id: Identifier
    description: NonEmptyText
    proposed_by: ShortText
    permissions_required: tuple[ShortText, ...] = ()
    evidence_refs: tuple[Identifier, ...] = ()


class Counterexample(ContractModel):
    counterexample_id: Identifier
    subject_id: SubjectId
    hypothesis_ref: Identifier
    description: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = Field(min_length=1)
    recorded_at: AwareDatetime


class DeliberationOutcome(StrEnum):
    ACT = "act"
    ASK = "ask"
    WAIT = "wait"
    CONTINUE_OBSERVING = "continue_observing"
    REST = "rest"
    REFUSE = "refuse"
    RECORD_UNRESOLVED = "record_unresolved"


class DeliberationRun(ContractModel):
    run_id: Identifier
    subject_id: SubjectId
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    trigger_event_ref: Identifier | None = None
    context_snapshot_id: Identifier
    attention_selection_id: Identifier | None = None
    goal_refs: tuple[Identifier, ...] = ()
    hypotheses: tuple[NonEmptyText, ...] = ()
    options: tuple[NonEmptyText, ...] = ()
    counterexample_refs: tuple[Identifier, ...] = ()
    outcome: DeliberationOutcome | None = None
    chosen_option: NonEmptyText | None = None
    model_name: ShortText
    model_version: ShortText
    graph_version: ShortText
    status: CognitiveStatus = CognitiveStatus.DECIDED

    @model_validator(mode="after")
    def _consistent_choice(self) -> "DeliberationRun":
        if (self.outcome is None) != (self.chosen_option is None):
            raise ValueError("outcome 与 chosen_option 必须同时存在或同时为空")
        if self.outcome in {DeliberationOutcome.ACT, DeliberationOutcome.ASK} and self.chosen_option not in self.options:
            raise ValueError("行动/询问的选择必须是 options 中的候选")
        return self


class RejectedOption(ContractModel):
    option: NonEmptyText
    reason: NonEmptyText


class DecisionRecord(ContractModel):
    decision_id: Identifier
    subject_id: SubjectId
    deliberation_id: Identifier
    created_at: AwareDatetime
    outcome: DeliberationOutcome
    chosen_option: NonEmptyText | None = None
    rejected_options: tuple[RejectedOption, ...] = ()
    unresolved: tuple[NonEmptyText, ...] = ()
    grounds: tuple[Identifier, ...] = ()
    permission_request_ref: Identifier | None = None

    @model_validator(mode="after")
    def _grounded_choice(self) -> "DecisionRecord":
        if self.outcome != DeliberationOutcome.RECORD_UNRESOLVED and not self.grounds:
            raise ValueError("非未决决定必须保留至少一个依据引用")
        return self


class ReflectionRecord(ContractModel):
    reflection_id: Identifier
    subject_id: SubjectId
    created_at: AwareDatetime
    trigger_ref: Identifier
    observations: tuple[NonEmptyText, ...] = Field(min_length=1)
    memory_candidate_ids: tuple[Identifier, ...] = ()
    goal_adjustment_refs: tuple[Identifier, ...] = ()
    skill_proposal_refs: tuple[Identifier, ...] = ()
    model_name: ShortText
    model_version: ShortText
