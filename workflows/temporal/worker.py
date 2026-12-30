"""Temporal worker（已确认基线目录 workflows/temporal/worker.py）。

承载 G2 GoalDeadlineTimer 工作流与落账活动；G3+ 的阶段工作流与活动在此按阶段注册。
可独立进程运行：
    python -m workflows.temporal.worker --port <port> --task-queue <queue> --db-url <postgres url> --ready-file <path>
也可由测试/运行器 import create_worker/run_worker 使用真实 SDK Worker。
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _ensure_paths() -> None:
    for part in (ROOT, ROOT / "src", ROOT / "services" / "ledger" / "src", ROOT / "services" / "kernel" / "src", ROOT / "services" / "actions" / "src", ROOT / "services" / "research" / "src", ROOT / "services" / "workshop" / "src", ROOT / "integrations", ROOT / "integrations" / "policy_opena", ROOT / "packages" / "huiji_contracts" / "src"):
        text = str(part)
        if text not in sys.path:
            sys.path.insert(0, text)


async def create_worker(client, task_queue: str, db_url: str = ""):
    _ensure_paths()
    if db_url:
        os.environ["HUIJI_G2_DB_URL"] = db_url
        os.environ["HUIJI_G4_DB_URL"] = db_url
        os.environ["HUIJI_G5_DB_URL"] = db_url
    from concurrent.futures import ThreadPoolExecutor
    from temporalio.worker import Worker

    from workflows.temporal.activities import record_deadline_elapsed_activity
    from workflows.temporal.activities.actions import G3_ACTIVITIES
    from workflows.temporal.activities.continuity import continuity_review_activity
    from workflows.temporal.activities.experiment import run_experiment_activity
    from workflows.temporal.activities.self_check import record_self_check_activity
    from workflows.temporal.workflows.action_pipeline import ActionPipelineWorkflow
    from workflows.temporal.workflows.continuity_review import ContinuityReviewWorkflow
    from workflows.temporal.workflows.experiment_pipeline import ExperimentPipelineWorkflow
    from workflows.temporal.workflows.goal_timer import GoalDeadlineTimer
    from workflows.temporal.workflows.self_check import SelfCheckTimer

    return Worker(
        client,
        task_queue=task_queue,
        workflows=[GoalDeadlineTimer, SelfCheckTimer, ActionPipelineWorkflow, ContinuityReviewWorkflow, ExperimentPipelineWorkflow],
        activities=[record_deadline_elapsed_activity, record_self_check_activity, continuity_review_activity, run_experiment_activity, *G3_ACTIVITIES],
        activity_executor=ThreadPoolExecutor(max_workers=8),
    )


async def run_worker(port: int, task_queue: str, db_url: str = ""):
    _ensure_paths()
    from temporalio.client import Client

    client = await Client.connect(f"127.0.0.1:{port}", namespace="default")
    return await create_worker(client, task_queue, db_url)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--task-queue", required=True)
    parser.add_argument("--db-url", default=os.environ.get("HUIJI_G2_DB_URL", ""))
    parser.add_argument("--ready-file", default="")
    args = parser.parse_args()
    worker = await run_worker(args.port, args.task_queue, args.db_url)
    task = asyncio.create_task(worker.run())
    if args.ready_file:
        Path(args.ready_file).write_text(str(os.getpid()), encoding="utf-8")
    try:
        await task
    finally:
        if args.ready_file:
            Path(args.ready_file).unlink(missing_ok=True)


if __name__ == "__main__":
    asyncio.run(main())
