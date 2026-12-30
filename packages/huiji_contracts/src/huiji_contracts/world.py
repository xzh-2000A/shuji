"""世界、实体、快照、工件、命令日志与仿真运行。"""
from __future__ import annotations

from typing import Any
from pydantic import AwareDatetime, Field
from .common import ContractModel
from .ids import Digest, Identifier, NonEmptyText, ShortText, SubjectId


class WorldSnapshot(ContractModel):
    snapshot_id: Identifier
    world_id: Identifier
    captured_at: AwareDatetime
    state_ref: NonEmptyText
    state_digest: Digest
    version_label: ShortText


class WorldEntity(ContractModel):
    entity_id: Identifier
    world_id: Identifier
    kind: ShortText
    state_ref: NonEmptyText
    valid_from: AwareDatetime
    valid_to: AwareDatetime | None = None


class Artifact(ContractModel):
    artifact_id: Identifier
    kind: ShortText
    storage_uri: NonEmptyText
    content_digest: Digest
    version: int = Field(ge=1)
    created_at: AwareDatetime
    creator: SubjectId
    license: ShortText | None = None


class CommandLog(ContractModel):
    command_id: Identifier
    world_id: Identifier
    intent_id: Identifier
    attempt_id: Identifier
    command_type: ShortText
    target: NonEmptyText
    accepted_at: AwareDatetime
    result_ref: Identifier | None = None


class SimulationRun(ContractModel):
    run_id: Identifier
    world_id: Identifier
    scenario_ref: Identifier
    seed: int
    code_version: ShortText
    inputs_digest: Digest
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    outputs_ref: Identifier | None = None
    is_synthetic: bool = True
