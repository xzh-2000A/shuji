"""领域事件信封、原始事件与投影检查点。"""
from __future__ import annotations

import hashlib
import json
from typing import Any
from pydantic import AwareDatetime, Field, model_validator
from .common import SCHEMA_VERSION, ContractModel
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


def payload_digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class DomainEvent(ContractModel):
    event_id: Identifier
    event_type: ShortText
    schema_version: ShortText = SCHEMA_VERSION
    subject_id: SubjectId
    actor: ShortText
    source: ShortText
    occurred_at: AwareDatetime
    recorded_at: AwareDatetime
    correlation_id: Identifier | None = None
    causation_id: Identifier | None = None
    idempotency_key: NonEmptyText
    purpose: ShortText
    consent_ref: Identifier | None = None
    payload: dict[str, Any]
    payload_digest: Digest

    @model_validator(mode="after")
    def _digest_matches(self) -> "DomainEvent":
        if payload_digest(self.payload) != self.payload_digest:
            raise ValueError("payload_digest 必须等于 canonical JSON 的 SHA-256")
        return self


class RawEvent(ContractModel):
    raw_event_id: Identifier
    source: ShortText
    subject_id: SubjectId
    received_at: AwareDatetime
    source_event_id: ShortText | None = None
    raw_payload_digest: Digest
    idempotency_key: NonEmptyText


class OutboxRecord(ContractModel):
    outbox_id: Identifier
    event_id: Identifier
    topic: ShortText
    available_at: AwareDatetime
    delivery_attempts: int = Field(default=0, ge=0)


class ProjectionCheckpoint(ContractModel):
    projection: ShortText
    event_id: Identifier
    event_seq: int = Field(ge=0)
    applied_at: AwareDatetime
    rebuilt_from: Identifier | None = None


# 平台审计记录：部署、迁移、备份、事故与告警必须与领域事实分开留痕。
class Deployment(ContractModel):
    deployment_id: Identifier
    environment: ShortText
    release_ref: Identifier
    deployed_at: AwareDatetime
    status: ShortText
    operator: ShortText


class Migration(ContractModel):
    migration_id: Identifier
    database_ref: ShortText
    revision: ShortText
    applied_at: AwareDatetime
    success: bool
    rollback_ref: Identifier | None = None


class Backup(ContractModel):
    backup_id: Identifier
    scope: ShortText
    location_ref: NonEmptyText
    content_digest: Digest
    created_at: AwareDatetime
    restore_verified_at: AwareDatetime | None = None


class Incident(ContractModel):
    incident_id: Identifier
    opened_at: AwareDatetime
    severity: ShortText
    summary: NonEmptyText
    closed_at: AwareDatetime | None = None


class Alert(ContractModel):
    alert_id: Identifier
    rule: ShortText
    triggered_at: AwareDatetime
    incident_ref: Identifier | None = None
    status: ShortText = "open"


Outbox = OutboxRecord
