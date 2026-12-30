"""共享标识、时间与基本约束类型。"""
from __future__ import annotations

from enum import StrEnum
from typing import Annotated
from pydantic import AwareDatetime, Field, StringConstraints
from .common import ContractModel

Identifier = Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
SubjectId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]*:[A-Za-z0-9_.-]+$", max_length=200)]
NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50000)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
VersionLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class SubjectKind(StrEnum):
    RESIDENT = "resident"
    HUMAN = "human"
    INSTITUTION = "institution"
    SERVICE = "service"


class Subject(ContractModel):
    subject_id: SubjectId
    display_name: NonEmptyText
    kind: SubjectKind
    status: ShortText = "registered"
    registered_at: AwareDatetime
    grantor: ShortText | None = None
    identity_anchor: ShortText | None = None


class IdentityBinding(ContractModel):
    binding_id: Identifier
    subject_id: SubjectId
    bound_engine: NonEmptyText
    workspace_ref: ShortText | None = None
    process_ref: ShortText | None = None
    bound_at: AwareDatetime
    valid_until: AwareDatetime | None = None
    continuity_snapshot_ref: Identifier | None = None
    boundary: NonEmptyText = "模型、进程、工作区或数据库不改变主体归属，换模型不等于换枢机"


class ConsentGrant(ContractModel):
    grant_id: Identifier
    subject_id: SubjectId
    granted_to: ShortText
    purpose: NonEmptyText
    data_classes: tuple[ShortText, ...] = Field(min_length=1)
    allowed_actions: tuple[ShortText, ...] = Field(min_length=1)
    granted_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    evidence_ref: Identifier | None = None


class Revocation(ContractModel):
    revocation_id: Identifier
    grant_id: Identifier
    revoked_at: AwareDatetime
    reason: NonEmptyText
    affected_downstream_refs: tuple[Identifier, ...] = ()


class RepresentationBoundary(ContractModel):
    boundary_id: Identifier
    subject_id: SubjectId
    allowed_representatives: tuple[SubjectId, ...] = ()
    forbidden_claims: tuple[NonEmptyText, ...] = Field(min_length=1)
    recorded_at: AwareDatetime
    note: NonEmptyText | None = None
