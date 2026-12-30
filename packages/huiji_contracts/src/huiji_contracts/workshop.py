"""可视化共同工坊：草稿分支、比较、恢复记录与贡献归属。"""
from __future__ import annotations

from enum import StrEnum
from typing import Any
from pydantic import AwareDatetime, Field
from .common import ContractModel
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class DraftStatus(StrEnum):
    DRAFT = "draft"
    SUBMITTED_FOR_REVIEW = "submitted_for_review"
    APPLIED = "applied"
    DISCARDED = "discarded"
    REVERTED = "reverted"


class DraftBranch(ContractModel):
    draft_id: Identifier
    base_ref: Identifier
    subject_id: SubjectId
    created_by: ShortText
    field_path: ShortText
    new_value: Any
    reason: NonEmptyText
    status: DraftStatus = DraftStatus.DRAFT
    created_at: AwareDatetime
    applies_to_ref: Identifier | None = None


class Comparison(ContractModel):
    comparison_id: Identifier
    subject_id: SubjectId
    baseline_ref: Identifier
    draft_ref: Identifier
    created_at: AwareDatetime
    diff_summary: tuple[NonEmptyText, ...] = Field(min_length=1)
    affected_refs: tuple[Identifier, ...] = ()


class Restoration(ContractModel):
    restoration_id: Identifier
    subject_id: SubjectId
    restored_to_ref: Identifier
    from_ref: Identifier
    restored_at: AwareDatetime
    reason: NonEmptyText
    creates_new_version: bool = True


class WorkshopContribution(ContractModel):
    contribution_id: Identifier
    contributor: SubjectId
    draft_or_run_ref: Identifier
    contribution_kind: ShortText
    attributed_at: AwareDatetime
    note: NonEmptyText | None = None
