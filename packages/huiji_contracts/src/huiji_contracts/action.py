"""行动意图、独立授权、尝试、回执、世界回读与对账。"""
from __future__ import annotations

from enum import StrEnum
from typing import Any
from pydantic import AwareDatetime, Field, model_validator
from .common import ContractModel, ExecutionStatus, ReconciliationStatus, ReceiptStage
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


class AuthorizationEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_CONFIRMATION = "require_confirmation"


class ActionIntent(ContractModel):
    intent_id: Identifier
    subject_id: SubjectId
    purpose: NonEmptyText
    action_type: ShortText
    target: NonEmptyText
    parameters: dict[str, Any] = {}
    idempotency_key: NonEmptyText
    requested_at: AwareDatetime
    decision_id: Identifier
    consent_ref: Identifier | None = None


class AuthorizationDecision(ContractModel):
    authorization_id: Identifier
    intent_id: Identifier
    subject_id: SubjectId
    effect: AuthorizationEffect
    reasons: tuple[NonEmptyText, ...] = Field(min_length=1)
    conditions: tuple[ShortText, ...] = ()
    policy_version: ShortText
    decided_at: AwareDatetime
    expires_at: AwareDatetime | None = None


class PolicyDecision(AuthorizationDecision):
    """授权策略的正式决定；与 AuthorizationDecision 同字段，保留方案实体名。"""


class ActionAttempt(ContractModel):
    attempt_id: Identifier
    intent_id: Identifier
    subject_id: SubjectId
    status: ExecutionStatus
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    adapter: ShortText
    adapter_version: ShortText
    authorization_ref: Identifier
    retry_of: Identifier | None = None
    idempotency_supported: bool | None = None

    def safe_to_auto_retry(self) -> bool:
        """保守判据：未知/成功/部分成功一律不自动重试。"""
        return self.status in {ExecutionStatus.FAILED, ExecutionStatus.CANCELLED} and self.idempotency_supported is True


class Receipt(ContractModel):
    receipt_id: Identifier
    attempt_id: Identifier
    intent_id: Identifier
    stage: ReceiptStage
    received_at: AwareDatetime
    source: ShortText
    raw_status: ShortText
    raw_payload_digest: Digest | None = None
    detail: ShortText | None = None


class WorldReadback(ContractModel):
    readback_id: Identifier
    attempt_id: Identifier
    intent_id: Identifier
    observed_at: AwareDatetime
    observer: ShortText
    matched: bool | None
    observed_state: dict[str, Any] = {}
    differences: tuple[ShortText, ...] = ()

    @model_validator(mode="after")
    def _differences_when_mismatch(self) -> "WorldReadback":
        if self.matched is False and not self.differences:
            raise ValueError("回读不匹配时必须列出差异")
        return self


class Reconciliation(ContractModel):
    reconciliation_id: Identifier
    attempt_id: Identifier
    intent_id: Identifier
    status: ReconciliationStatus
    reconciled_at: AwareDatetime
    readback_id: Identifier | None = None
    notes: NonEmptyText

    @model_validator(mode="after")
    def _known_outcomes_need_readback(self) -> "Reconciliation":
        if self.status in {ReconciliationStatus.MATCHED, ReconciliationStatus.PARTIAL, ReconciliationStatus.FAILED} and self.readback_id is None:
            raise ValueError("matched/partial/failed 对账必须有世界回读依据")
        return self
