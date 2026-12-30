"""G4 Temporal 长任务：跨天等待与重启后的连续性评审。

基线落点 workflows/temporal/workflows/continuity_review.py。工作流只负责按真实目标时刻等待
（workflow.wait_condition 定时器）并可接收取消信号；真正的持久化核对由 activities/continuity.py
在 worker 进程中打开真实 G1Store 完成。可在等待中途停止并重启 worker 与 dev server。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from temporalio import workflow
from temporalio.common import RetryPolicy

from workflows.temporal.activities.continuity import continuity_review_activity


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class ContinuityReviewInput:
    subject_id: str
    review_id: str
    snapshot_id: str
    fire_at_iso: str
    worker_restarted_before_fire: bool = False


@workflow.defn(name="huiji.g4.ContinuityReview")
class ContinuityReviewWorkflow:
    def __init__(self) -> None:
        self._cancelled = False
        self._restarted = False

    @workflow.signal
    def cancel(self) -> None:
        self._cancelled = True

    @workflow.signal
    def mark_restarted(self) -> None:
        """外部重启观察信号：worker/dev server 在期限前完成恢复后由编排脚本发送。"""
        self._restarted = True

    @workflow.run
    async def run(self, inp: ContinuityReviewInput) -> dict:
        info = workflow.info()
        started = workflow.now()
        fire_at = _parse_iso(inp.fire_at_iso)
        remaining = (fire_at - started).total_seconds()
        if inp.subject_id != "self:huiji":
            raise ValueError("G4 continuity review only accepts subject self:huiji")
        if remaining > 0:
            try:
                await workflow.wait_condition(lambda: self._cancelled, timeout=timedelta(seconds=remaining))
            except asyncio.TimeoutError:
                pass
        fired = workflow.now()
        waited = (fired - started).total_seconds()
        if self._cancelled:
            return {
                "review_id": inp.review_id,
                "subject_id": inp.subject_id,
                "status": "cancelled",
                "workflow_id": info.workflow_id,
                "run_id": info.run_id,
                "cancelled_at_iso": _iso(fired),
                "waited_seconds": round(waited, 3),
                "snapshot_id": inp.snapshot_id,
            }
        payload = {
            "subject_id": inp.subject_id,
            "review_id": inp.review_id,
            "snapshot_id": inp.snapshot_id,
            "started_at_iso": _iso(started),
            "fire_at_iso": inp.fire_at_iso,
            "fired_at_iso": _iso(fired),
            "waited_seconds": round(waited, 3),
            "worker_restarted_before_fire": bool(inp.worker_restarted_before_fire or self._restarted),
            "workflow_id": info.workflow_id,
            "run_id": info.run_id,
            "first_execution_run_id": info.first_execution_run_id,
        }
        result = await workflow.execute_activity(
            continuity_review_activity,
            payload,
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        return {**result, "status": "completed", "workflow_id": info.workflow_id, "run_id": info.run_id}
