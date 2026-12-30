"""连续性快照、自传、倾向、技能版本、模型换装试验与回退点。"""
from __future__ import annotations

from enum import StrEnum
from pydantic import AwareDatetime, Field, model_validator
from .common import ContractModel
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


class SkillStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"


class StorySnapshot(ContractModel):
    snapshot_id: Identifier
    subject_id: SubjectId
    version: int = Field(ge=1)
    captured_at: AwareDatetime
    autobiography_memory_ids: tuple[Identifier, ...] = Field(min_length=1)
    value_commitments: tuple[NonEmptyText, ...] = Field(min_length=1)
    open_commitment_ids: tuple[Identifier, ...] = ()
    key_relationship_refs: tuple[Identifier, ...] = ()
    skill_version_ids: tuple[Identifier, ...] = ()
    model_label: ShortText
    snapshot_digest: Digest


ContinuitySnapshot = StorySnapshot  # 兼容旧草稿名称；正式实体名为 StorySnapshot。


class TraitObservation(ContractModel):
    trait: ShortText
    value_label: ShortText
    evidence_refs: tuple[Identifier, ...] = Field(min_length=1)


class TraitProfile(ContractModel):
    profile_id: Identifier
    subject_id: SubjectId
    version: int = Field(ge=1)
    recorded_at: AwareDatetime
    observations: tuple[TraitObservation, ...] = ()
    boundary: NonEmptyText = "行为倾向的有来源记录，不是心理量表认证或主观感受证据"
    previous_profile_id: Identifier | None = None


class SkillVersion(ContractModel):
    skill_id: Identifier
    version: int = Field(ge=1)
    status: SkillStatus
    description: NonEmptyText
    evidence_refs: tuple[Identifier, ...] = ()
    created_at: AwareDatetime
    supersedes: Identifier | None = None


class ModelMigrationStatus(StrEnum):
    PLANNED = "planned"
    EVALUATING = "evaluating"
    PASSED = "passed"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class ModelMigrationTrial(ContractModel):
    trial_id: Identifier
    subject_id: SubjectId
    from_model: ShortText
    to_model: ShortText
    frozen_snapshot_id: Identifier
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    status: ModelMigrationStatus
    consistency_findings: tuple[NonEmptyText, ...] = ()
    reviewer_role: ShortText = "evaluation_pending_independent_review"

    @model_validator(mode="after")
    def _decision_requires_time(self) -> "ModelMigrationTrial":
        if self.status != ModelMigrationStatus.PLANNED and self.finished_at is None:
            raise ValueError("进入评估/完成状态后必须记录 finished_at 或当前评估时间")
        return self


class RollbackPoint(ContractModel):
    rollback_id: Identifier
    subject_id: SubjectId
    created_at: AwareDatetime
    reason: NonEmptyText
    snapshot_id: Identifier
    code_version: ShortText
    data_backup_ref: Identifier | None = None
