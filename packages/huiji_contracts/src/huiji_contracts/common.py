"""跨域基类与状态词汇。"""
from __future__ import annotations

from enum import StrEnum
from typing import Any
from pydantic import BaseModel, ConfigDict

SCHEMA_VERSION = "huiji.contract/1"
PACKAGE_VERSION = "0.1.0"


class ContractModel(BaseModel):
    """所有领域值对象不可变、拒绝未知字段；写入由服务层另行授权。"""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_assignment=False)


class CognitiveStatus(StrEnum):
    OBSERVED = "observed"
    INFERRED = "inferred"
    GUESSED = "guessed"
    INTERPRETATION = "interpretation"
    DECIDED = "decided"
    VERIFIED_KNOWLEDGE = "verified_knowledge"


class MemoryStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    REVISED = "revised"
    RETRACTED = "retracted"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"


class ReceiptStage(StrEnum):
    SUBMITTED = "submitted"
    DELIVERED = "delivered"
    EXECUTED = "executed"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class ExecutionStatus(StrEnum):
    PLANNED = "planned"
    AUTHORIZED = "authorized"
    DENIED = "denied"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    PARTIAL_SUCCESS = "partial_success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class ReconciliationStatus(StrEnum):
    MATCHED = "matched"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"
