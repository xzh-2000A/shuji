"""G5 Temporal 实验流水线：预注册的冻结版本 → 已登记切点 → 受追踪实验运行 → 回执。

工作流不直接访问数据库；活动在 worker 中重新打开真实 PostgreSQL 账本，执行分析并记录 run。
运行模式明确区分 record_replay / recompute / new_run，不把回放冒充重新计算。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

from workflows.temporal.activities.experiment import run_experiment_activity


@dataclass
class ExperimentPipelineInput:
    subject_id: str
    experiment_id: str
    preregistration_id: str
    cutpoint_id: str
    records: list[dict[str, Any]]
    parameters: dict[str, Any] = field(default_factory=dict)
    mode: str = "recompute"
    code_version: str = "g5-temporal-v1"
    environment_ref: str = "Temporal worker + PostgreSQL G1/G5 ledger + .local/workspace/native/materials.json"
    replay_of: str | None = None
    trace_ref: str | None = None


@workflow.defn(name="huiji.g5.ExperimentPipeline")
class ExperimentPipelineWorkflow:
    @workflow.run
    async def run(self, inp: ExperimentPipelineInput) -> dict:
        info = workflow.info()
        if inp.subject_id != "self:huiji":
            raise ValueError("G5 experiment pipeline only accepts subject self:huiji")
        if inp.mode not in ("record_replay", "recompute", "new_run"):
            raise ValueError("invalid G5 experiment mode")
        payload = {
            "subject_id": inp.subject_id, "experiment_id": inp.experiment_id, "preregistration_id": inp.preregistration_id,
            "cutpoint_id": inp.cutpoint_id, "records": inp.records, "parameters": inp.parameters, "mode": inp.mode,
            "code_version": inp.code_version, "environment_ref": inp.environment_ref, "replay_of": inp.replay_of,
            "trace_ref": inp.trace_ref, "workflow_id": info.workflow_id, "run_id": info.run_id,
        }
        result = await workflow.execute_activity(
            run_experiment_activity, payload, start_to_close_timeout=timedelta(seconds=180),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )
        # 保留账本运行 run_id，同时单列 Temporal 自身的 run_id，避免两个运行标识互相覆盖。
        return {**result, "status": "completed", "workflow_id": info.workflow_id, "temporal_run_id": info.run_id}
