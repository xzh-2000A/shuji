"""内感受：原始测量、综合状态、阈值事件与自述分开。"""
from __future__ import annotations

from enum import StrEnum
from pydantic import AwareDatetime, Field
from .common import ContractModel
from .ids import Identifier, NonEmptyText, ShortText, SubjectId


class SampleLayer(StrEnum):
    RAW = "raw_measurement"
    AGGREGATED = "aggregated_state"
    SELF_REPORT = "self_report"


class TelemetrySample(ContractModel):
    sample_id: Identifier
    subject_id: SubjectId
    metric: ShortText
    value: float
    unit: ShortText
    observed_at: AwareDatetime
    source: ShortText
    layer: SampleLayer = SampleLayer.RAW
    run_id: Identifier | None = None


class AggregatedState(ContractModel):
    state_id: Identifier
    subject_id: SubjectId
    computed_at: AwareDatetime
    label: ShortText
    severity: float = Field(ge=0.0, le=1.0)
    window_seconds: int = Field(gt=0)
    source_sample_ids: tuple[Identifier, ...] = Field(min_length=1)
    policy_version: ShortText


class ThresholdEvent(ContractModel):
    threshold_event_id: Identifier
    state_id: Identifier
    crossed_at: AwareDatetime
    policy_version: ShortText
    action_hint: ShortText


class SelfReport(ContractModel):
    report_id: Identifier
    subject_id: SubjectId
    content: NonEmptyText
    reported_at: AwareDatetime
    source: ShortText = "self_report"
    verified_as_fact: bool = False
