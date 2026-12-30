"""G2 Temporal 活动：把真实到期事件写入 G1 账本。

同一目录还承载 G3+ 的 Temporal 活动；活动在独立 worker 进程中执行，只通过 G1Store
追加带主体归属的观察记录，不直接改决定或事实。
"""
from __future__ import annotations

import os

from temporalio import activity


@activity.defn(name="huiji.g2.RecordDeadlineElapsed")
def record_deadline_elapsed_activity(payload: dict) -> dict:
    """Runs in the worker process: append the real deadline-elapsed observation to G1Store."""
    from huiji_kernel import CognitiveKernel
    from huiji_ledger import G1Store

    db_url = os.environ.get("HUIJI_G2_DB_URL", "")
    if not db_url:
        raise RuntimeError("HUIJI_G2_DB_URL is required for G2 deadline activity")
    store = G1Store(db_url)
    try:
        kernel = CognitiveKernel(store)
        observation = kernel.record_observation(
            signal="neutral",
            content=(
                f"goal deadline elapsed: goal_id={payload['goal_id']} "
                f"deadline_iso={payload['deadline_iso']} fired_at={payload['fired_at_iso']} "
                f"workflow_id={payload['workflow_id']} run_id={payload['run_id']}"
            ),
            source="temporal.GoalDeadlineTimer",
            goal_id=payload["goal_id"],
            occurred_at=payload["fired_at_iso"],
        )
    finally:
        store.close()
    return {"observation_id": observation["record_id"], "event_id": observation["event_id"], "goal_id": payload["goal_id"], "source": observation["source"]}
