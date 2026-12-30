"""G2 真实实时期限：目标截止定时器（已确认基线目录 workflows/temporal/workflows/goal_timer.py）。

工作流只负责按真实截止时刻等待（workflow.wait_condition 定时器）；定时器到期后调用
activities/ 中的 record_deadline_elapsed_activity，在真实 G1Store 上写入一条
source=temporal 的观察记录，之后内核的下一次 cycle 读取真实时钟并把过期目标从注意候选中排除。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from temporalio import workflow
from temporalio.common import RetryPolicy

from workflows.temporal.activities import record_deadline_elapsed_activity


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class GoalDeadlineInput:
    goal_id: str
    deadline_iso: str
    label: str = ""


@workflow.defn(name="huiji.g2.GoalDeadlineTimer")
class GoalDeadlineTimer:
    def __init__(self) -> None:
        self._cancelled = False

    @workflow.signal
    def cancel(self) -> None:
        self._cancelled = True

    @workflow.run
    async def run(self, inp: GoalDeadlineInput) -> dict:
        info = workflow.info()
        deadline = _parse_iso(inp.deadline_iso)
        now = workflow.now()
        remaining = (deadline - now).total_seconds()
        waited = remaining if remaining > 0 else 0.0
        if remaining > 0:
            try:
                await workflow.wait_condition(lambda: self._cancelled, timeout=timedelta(seconds=remaining))
            except asyncio.TimeoutError:
                pass
        cancelled = self._cancelled
        fired = workflow.now()
        payload = {
            "goal_id": inp.goal_id,
            "deadline_iso": inp.deadline_iso,
            "fired_at_iso": _iso(fired),
            "workflow_id": info.workflow_id,
            "run_id": info.run_id,
            "waited_seconds": round(waited, 3),
            "timed_out": not cancelled,
        }
        result = await workflow.execute_activity(
            record_deadline_elapsed_activity,
            payload,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        payload["observation_id"] = result["observation_id"]
        payload["event_id"] = result["event_id"]
        return payload
