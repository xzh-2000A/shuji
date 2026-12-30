"""真实周期自检的 Temporal 活动：采集本机资源并写入同一条枢机 G1 账本。

工作流只提供真实时钟到期；活动进程在到期时实际读取 psutil 资源，追加
``g2.internal_state`` 和一条 neutral ``g2.observation``（source=temporal.SelfCheckTimer），
再追加 ``g2.self_check_tick`` 关联该观察，以便调度器知道这一周期已完成且可衔接下一周期。
"""
from __future__ import annotations

import os

from temporalio import activity


@activity.defn(name="huiji.g2.RecordSelfCheck")
def record_self_check_activity(payload: dict) -> dict:
    from huiji_kernel.runtime import CognitiveKernel
    from huiji_ledger import G1Store

    db_url = os.environ.get("HUIJI_G2_DB_URL", "")
    if not db_url:
        raise RuntimeError("HUIJI_G2_DB_URL is required for G2 self-check activity")
    store = G1Store(db_url)
    try:
        kernel = CognitiveKernel(store)
        resource = kernel.record_resource_reading()
        content = (
            f"self-check tick：sequence={payload['sequence']} "
            f"available_memory_mb={resource.get('available_memory_mb')} "
            f"process_rss_mb={resource.get('process_rss_mb')} "
            f"source={resource.get('source')} resource_id={resource.get('resource_id')} "
            f"workflow_id={payload['workflow_id']} run_id={payload['run_id']}"
        )
        observation = kernel.record_observation(
            signal="neutral",
            content=content,
            source="temporal.SelfCheckTimer",
            goal_id=None,
            occurred_at=payload["fired_at_iso"],
        )
        tick = {
            "tick_id": f"selfcheck-{payload['sequence']:06d}-{payload['run_id'][:8]}",
            "sequence": int(payload["sequence"]),
            "layer": "internal_state",
            "subject_id": "self:huiji",
            "observation_id": observation["record_id"],
            "resource_id": resource.get("resource_id"),
            "due_iso": payload["due_iso"],
            "fired_at_iso": payload["fired_at_iso"],
            "workflow_id": payload["workflow_id"],
            "run_id": payload["run_id"],
            "interval_seconds": payload.get("interval_seconds"),
            "available_memory_mb": resource.get("available_memory_mb"),
            "process_rss_mb": resource.get("process_rss_mb"),
            "source": resource.get("source"),
        }
        event = kernel.store.append("g2.self_check_tick", tick)
    finally:
        store.close()
    return {
        "observation_id": observation["record_id"],
        "event_id": tick.get("event_id") or str(event.get("id", "")),
        "resource_id": resource.get("resource_id"),
        "sequence": tick["sequence"],
        "fired_at_iso": payload["fired_at_iso"],
    }
