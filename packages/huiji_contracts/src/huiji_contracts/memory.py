"""经历、语义、技能、关系、自传、未决问题及修订/撤回/使用。"""
from __future__ import annotations

from enum import StrEnum
from pydantic import AwareDatetime, Field, model_validator
from .common import ContractModel, MemoryStatus
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


class MemoryKind(StrEnum):
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    SKILL = "skill"
    RELATIONAL = "relational"
    AUTOBIOGRAPHICAL = "autobiographical"
    UNRESOLVED_QUESTION = "unresolved_question"


class MemoryItem(ContractModel):
    memory_id: Identifier
    subject_id: SubjectId
    kind: MemoryKind
    status: MemoryStatus
    content: NonEmptyText
    source_refs: tuple[Identifier, ...] = Field(min_length=1)
    recorded_at: AwareDatetime
    valid_from: AwareDatetime | None = None
    valid_to: AwareDatetime | None = None
    consent_ref: Identifier | None = None
    revision_of: Identifier | None = None
    version: int = Field(default=1, ge=1)
    content_digest: Digest | None = None

    @model_validator(mode="after")
    def _validity(self) -> "MemoryItem":
        if self.valid_to is not None and self.valid_from is not None and self.valid_to <= self.valid_from:
            raise ValueError("记忆有效区间结束必须晚于开始")
        if self.status == MemoryStatus.CANDIDATE and self.revision_of is not None and self.version == 1:
            raise ValueError("修订版本不能仍标为 version=1 的候选")
        return self


class Source(ContractModel):
    source_id: Identifier
    kind: ShortText
    locator: NonEmptyText
    recorded_at: AwareDatetime
    content_digest: Digest | None = None
    status: ShortText = "unverified"


class MemoryVersion(ContractModel):
    memory_id: Identifier
    version: int = Field(ge=1)
    recorded_at: AwareDatetime
    status: MemoryStatus
    content: NonEmptyText
    source_refs: tuple[Identifier, ...] = Field(min_length=1)
    reason: NonEmptyText | None = None


class EvidenceLink(ContractModel):
    link_id: Identifier
    memory_id: Identifier
    evidence_kind: ShortText
    evidence_ref: Identifier
    relation: ShortText
    recorded_at: AwareDatetime


class MemoryConflict(ContractModel):
    conflict_id: Identifier
    subject_id: SubjectId
    left_memory_id: Identifier
    right_memory_id: Identifier
    detected_at: AwareDatetime
    description: NonEmptyText
    resolution_status: ShortText = "unresolved"

    @model_validator(mode="after")
    def _not_self(self) -> "MemoryConflict":
        if self.left_memory_id == self.right_memory_id:
            raise ValueError("冲突双方必须是不同记忆")
        return self


class Retraction(ContractModel):
    retraction_id: Identifier
    memory_id: Identifier
    reason: NonEmptyText
    retracted_at: AwareDatetime
    affected_downstream_refs: tuple[Identifier, ...] = ()


class MemoryUseEvent(ContractModel):
    use_id: Identifier
    memory_id: Identifier
    subject_id: SubjectId
    used_at: AwareDatetime
    purpose: ShortText
    run_id: Identifier | None = None
