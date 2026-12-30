"""G2 真实周期自检定时器：用 Temporal durable timer 驱动持续认知循环。

不是测试替身：到期由 Temporal 服务真实时钟触发，活动在 worker 进程里实际读取本机
资源并写回枢机 G1 PostgreSQL 账本。每次工作流只完成一个周期；活动回执成功后由
cognition 进程依据已落账、已完整 cycle 的观察启动下一周期的独立工作流。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from temporalio import workflow
from temporalio.common import RetryPolicy

from workflows.temporal.activities.self_check import record_self_check_activity


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class SelfCheckInput:
    sequence: int
    due_iso: str
    interval_seconds: int = 300


@workflow.defn(name="huiji.g2.SelfCheckTimer")
class SelfCheckTimer:
    def __init__(self) -> None:
        self._cancelled = False

    @workflow.signal
    def cancel(self) -> None:
        self._cancelled = True

    @workflow.run
    async def run(self, inp: SelfCheckInput) -> dict:
        info = workflow.info()
        due = _parse_iso(inp.due_iso)
        remaining = (due - workflow.now()).total_seconds()
        waited = remaining if remaining > 0 else 0.0
        if remaining > 0:
            try:
                await workflow.wait_condition(lambda: self._cancelled, timeout=timedelta(seconds=remaining))
            except asyncio.TimeoutError:
                pass
        cancelled = self._cancelled
        fired = workflow.now()
        payload = {
            "sequence": inp.sequence,
            "due_iso": inp.due_iso,
            "fired_at_iso": _iso(fired),
            "workflow_id": info.workflow_id,
            "run_id": info.run_id,
            "interval_seconds": inp.interval_seconds,
            "waited_seconds": round(waited, 3),
            "timed_out": not cancelled,
        }
        result = await workflow.execute_activity(
            record_self_check_activity,
            payload,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=3),
        )
        payload["observation_id"] = result["observation_id"]
        payload["event_id"] = result["event_id"]
        return payload
