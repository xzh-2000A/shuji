"""科研系统：问题、假说、预注册、实验、运行、发现、复现、评审与贡献。"""
from __future__ import annotations

from enum import StrEnum
from typing import Any
from pydantic import AwareDatetime, Field, model_validator
from .common import CognitiveStatus, ContractModel
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


class QuestionStatus(StrEnum):
    OPEN = "open"
    ACTIVE = "active"
    ANSWERED_TENTATIVELY = "answered_tentatively"
    CLOSED = "closed"
    WITHDRAWN = "withdrawn"


class PreregistrationStatus(StrEnum):
    DRAFT = "draft"
    FROZEN = "frozen"
    AMENDED_AFTER_START = "amended_after_start"
    WITHDRAWN = "withdrawn"


class RunMode(StrEnum):
    RECORD_REPLAY = "record_replay"
    RECOMPUTE = "recompute"
    NEW_RUN = "new_run"


class ResearchQuestion(ContractModel):
    question_id: Identifier
    subject_id: SubjectId
    owner: SubjectId
    question: NonEmptyText
    status: QuestionStatus
    created_at: AwareDatetime
    background: NonEmptyText | None = None


class Hypothesis(ContractModel):
    hypothesis_id: Identifier
    question_id: Identifier
    statement: NonEmptyText
    prediction: NonEmptyText
    status: ShortText = "proposed"
    competes_with: tuple[Identifier, ...] = ()
    epistemic_status: CognitiveStatus = CognitiveStatus.GUESSED


class Preregistration(ContractModel):
    preregistration_id: Identifier
    question_id: Identifier
    version: int = Field(ge=1)
    status: PreregistrationStatus
    hypothesis_ids: tuple[Identifier, ...] = Field(min_length=1)
    planned_analyses: tuple[NonEmptyText, ...] = Field(min_length=1)
    stopping_rule: NonEmptyText
    recorded_at: AwareDatetime
    frozen_at: AwareDatetime | None = None
    deviation_of: Identifier | None = None
    reason_for_change: NonEmptyText | None = None

    @model_validator(mode="after")
    def _freeze_requires_time(self) -> "Preregistration":
        if self.status == PreregistrationStatus.FROZEN and self.frozen_at is None:
            raise ValueError("冻结预注册必须有 frozen_at")
        if self.status == PreregistrationStatus.AMENDED_AFTER_START and self.deviation_of is None:
            raise ValueError("开始后修订必须指向原预注册 deviation_of")
        return self


class Experiment(ContractModel):
    experiment_id: Identifier
    preregistration_id: Identifier
    title: NonEmptyText
    status: ShortText
    started_at: AwareDatetime | None = None


class ExperimentRun(ContractModel):
    run_id: Identifier
    experiment_id: Identifier
    mode: RunMode
    code_version: ShortText
    environment_ref: Identifier
    inputs_digest: Digest
    parameters: dict[str, Any] = {}
    random_seed: int | None = None
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    outcome: ShortText | None = None
    failed_reason: NonEmptyText | None = None


Run = ExperimentRun  # 方案规定的正式实体名；ExperimentRun 为兼容旧草稿的别名。


class DatasetSlice(ContractModel):
    slice_id: Identifier
    dataset_ref: Identifier
    digest: Digest
    captured_from: AwareDatetime | None = None
    captured_to: AwareDatetime | None = None
    exclusions: tuple[NonEmptyText, ...] = ()


class Finding(ContractModel):
    finding_id: Identifier
    question_id: Identifier
    run_ids: tuple[Identifier, ...] = Field(min_length=1)
    statement: NonEmptyText
    epistemic_status: CognitiveStatus
    created_at: AwareDatetime


class ReproductionPack(ContractModel):
    pack_id: Identifier
    finding_id: Identifier
    artifact_digests: tuple[Digest, ...] = Field(min_length=1)
    dataset_digests: tuple[Digest, ...] = ()
    environment_ref: Identifier
    procedure_ref: NonEmptyText
    code_license: ShortText
    data_license: ShortText
    outcome: ShortText
    created_at: AwareDatetime


class Review(ContractModel):
    review_id: Identifier
    target_ref: Identifier
    reviewer: ShortText
    role: ShortText
    verdict: ShortText
    notes: NonEmptyText
    submitted_at: AwareDatetime


class Contribution(ContractModel):
    contribution_id: Identifier
    contributor: SubjectId
    target_ref: Identifier
    role: ShortText
    description: NonEmptyText
    recorded_at: AwareDatetime
