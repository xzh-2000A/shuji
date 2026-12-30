"""情感评价、强度、衰减与带来源的功能性情感状态。"""
from __future__ import annotations

from enum import StrEnum
from typing import Literal
from pydantic import AwareDatetime, Field
from .common import ContractModel
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class AppraisalAgency(StrEnum):
    SELF = "self"
    OTHER = "other"
    CIRCUMSTANCE = "circumstance"
    UNKNOWN = "unknown"


class Appraisal(ContractModel):
    appraisal_id: Identifier
    subject_id: SubjectId
    event_ref: Identifier
    goal_refs: tuple[Identifier, ...] = ()
    standard_refs: tuple[Identifier, ...] = ()
    belief_refs: tuple[Identifier, ...] = ()
    desirability: float | None = Field(default=None, ge=-1.0, le=1.0)
    likelihood: float | None = Field(default=None, ge=0.0, le=1.0)
    agency: AppraisalAgency = AppraisalAgency.UNKNOWN
    novelty: float | None = Field(default=None, ge=0.0, le=1.0)
    norm_compatibility: float | None = Field(default=None, ge=-1.0, le=1.0)
    intensity: float = Field(ge=0.0, le=1.0)
    decay_rate_per_hour: float = Field(ge=0.0)
    recorded_at: AwareDatetime
    model_name: ShortText
    model_version: ShortText
    reason: NonEmptyText

    @classmethod
    def _validate_intensity(cls, value: float) -> float:
        return value


class AffectState(ContractModel):
    state_id: Identifier
    subject_id: SubjectId
    label: ShortText
    intensity: float = Field(ge=0.0, le=1.0)
    computed_at: AwareDatetime
    derived_from_appraisal_ids: tuple[Identifier, ...] = Field(min_length=1)
    decay_notice: NonEmptyText
    evidence_boundary: Literal["functional_affect_signal_not_subjective_proof"] = "functional_affect_signal_not_subjective_proof"


class DecayRecord(ContractModel):
    decay_id: Identifier
    state_id: Identifier
    from_intensity: float = Field(ge=0.0, le=1.0)
    to_intensity: float = Field(ge=0.0, le=1.0)
    computed_at: AwareDatetime
    model_version: ShortText
