"""时间、有效区间、时钟快照、计时器与等待条件。"""
from __future__ import annotations

from pydantic import AwareDatetime, Field, model_validator
from .common import ContractModel
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class TimeInterval(ContractModel):
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None

    @model_validator(mode="after")
    def _ordered(self) -> "TimeInterval":
        if self.valid_to is not None and self.valid_to <= self.valid_from:
            raise ValueError("valid_to 必须晚于 valid_from")
        return self


class EventTimes(ContractModel):
    occurred_at: AwareDatetime
    recorded_at: AwareDatetime
    validity: TimeInterval | None = None


class ClockSnapshot(ContractModel):
    clock_id: Identifier
    subject_id: SubjectId
    wall_time_utc: AwareDatetime
    monotonic_ns: int = Field(ge=0)
    timezone_name: NonEmptyText
    calibration_source: ShortText


class Timer(ContractModel):
    timer_id: Identifier
    subject_id: SubjectId
    purpose: NonEmptyText
    due_at: AwareDatetime
    clock_domain: ShortText
    correlation_id: Identifier | None = None


class WaitCondition(ContractModel):
    wait_id: Identifier
    subject_id: SubjectId
    reason: NonEmptyText
    wake_on_event_types: tuple[ShortText, ...] = ()
    wake_at: AwareDatetime | None = None
    state: ShortText = "waiting"
