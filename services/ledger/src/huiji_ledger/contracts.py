"""领域值枚举。所有账本写入先经过语义校验，数据库再用约束与触发器兜底。"""
from enum import Enum


class SubjectKind(str, Enum):
    RESIDENT = "resident"
    HUMAN = "human"
    INSTITUTION = "institution"
    SERVICE = "service"


class ClaimKind(str, Enum):
    QUESTION = "question"
    GUESS = "guess"
    INTERPRETATION = "interpretation"
    HYPOTHESIS = "hypothesis"


class OutcomeKind(str, Enum):
    CONFIRMED_SUCCESS = "confirmed_success"
    CONFIRMED_FAILURE = "confirmed_failure"
    OBSERVED_NO_CHANGE = "observed_no_change"
    UNKNOWN = "unknown"


class Disposition(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED_INCOMPLETE = "stopped_incomplete"


class EventKind(str, Enum):
    SAVED = "saved"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"
