"""G1 Temporal runtime: durable waits + cross-restart recovery for real actions.

This module is the *runtime* layer above :class:`huiji_ledger.g1.G1Store`.  It
does not own any business state: every object (subject, goal, memory, action
intent, execution attempt, result, domain event, outbox row) is written through
the G1 PostgreSQL store inside Temporal activities.  Temporal owns only the
workflow orchestration state (history, timers, signals, retries).

What the workflow proves when run against a real Temporal dev server with
``--db-filename`` persistence (see ``tests/test_g1_temporal.py``):

* phase 1 records the action intent in PostgreSQL and then waits durably in
  workflow state (``workflow.wait_condition`` with a persisted timer);
* the dev server process can be terminated and restarted on the same SQLite
  store while the worker is gone; a new worker resumes the same run;
* an explicit ``resume`` signal (or the durable timer timeout) lets phase 2
  record the execution attempt, result and completed goal in PostgreSQL;
* Temporal retries after a simulated post-commit/pre-ack worker loss replay
  the same idempotency keys, so ``actions``/``domain_events``/``outbox_events``
  keep exactly one row per business fact.

Boundaries: a local Temporal dev server is not a production deployment; the
adapter is a synthetic G1 activity, not a real external device or a real user
action; nothing here claims real-world side effects, scientific validity, or
delivery to Kafka (the outbox relay is a separate runtime).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy

# --------------------------------------------------------------------------- inputs


@dataclass
class PersistedActionInput:
    """Workflow input.  ``store_url`` is a real PostgreSQL SQLAlchemy URL."""

    store_url: str
    run_key: str
    subject_id: str = "self:huiji"
    goal_title: str = "G1 Temporal 持久行动目标"
    goal_description: str = "G1: Temporal 持久等待/跨重启恢复/动作幂等"
    memory_content: str = "G1 Temporal 合成经历：发起一次需要跨重启恢复的行动。"
    memory_source: str = "g1-temporal-synthetic"
    action_kind: str = "synthetic.g1.temporal_action"
    action_target: str = "isolated-synthetic-target"
    action_payload: dict[str, Any] = field(default_factory=dict)
    result_summary: str = "synthetic action completed after restart"
    adapter: str = "temporal-synthetic-adapter"
    wait_seconds: int = 300
    complete_goal: bool = True
    # Fault injection: first activity attempt commits to PostgreSQL and then
    # raises before returning to Temporal, forcing a real Temporal retry.
    fault_after_intent_commit: bool = True
    fault_after_result_commit: bool = True
    attempt_log_path: str = ""


@dataclass
class PersistedActionResult:
    """Workflow result read back from the workflow and from PostgreSQL."""

    workflow_id: str
    run_id: str
    first_run_id: str
    task_queue: str
    subject_id: str
    goal_id: str
    memory_id: str
    action_id: str
    setup: dict[str, Any]
    phase1: dict[str, Any]
    phase2: dict[str, Any]
    readback: dict[str, Any]
    resumed_by_signal: bool
    timed_out: bool
    workflow_status: str


# --------------------------------------------------------------------------- helpers


def _append_attempt_log(path: str, line: dict[str, Any]) -> None:
    """Best-effort evidence log written by activities (not business state)."""
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def _info_line(activity_name: str, inp: PersistedActionInput, **extra: Any) -> None:
    info = activity.info()
    line = {
        "activity": activity_name,
        "activity_id": info.activity_id,
        "attempt": info.attempt,
        "workflow_id": info.workflow_id,
        "workflow_run_id": info.workflow_run_id,
        "task_queue": info.task_queue,
        "run_key": inp.run_key,
    }
    line.update(extra)
    _append_attempt_log(inp.attempt_log_path, line)


def _state_summary(state: dict[str, Any], action_id: str) -> dict[str, Any]:
    """Small JSON-safe summary of a G1Store.read_subject_state() snapshot."""
    subject = state["subject"]
    action_events = [
        {
            "event_type": e["event_type"],
            "id": e["id"],
            "seq": e["seq"],
            "idempotency_key": e["idempotency_key"],
        }
        for e in state["events"]
        if e.get("aggregate_type") == "action" and str(e.get("aggregate_id")) == action_id
    ]
    outbox = [
        {
            "id": o["id"],
            "event_type": o["event_type"],
            "aggregate_id": o["aggregate_id"],
            "status": o["status"],
            "event_seq": o["event_seq"],
        }
        for o in state["outbox"]
    ]
    return {
        "subject_id": subject["subject_id"],
        "subject_display_name": subject.get("display_name"),
        "subject_granted_by": subject.get("granted_by"),
        "goals": [
            {
                "id": g["id"],
                "title": g["title"],
                "status": g["status"],
                "version": g["version"],
                "idempotency_key": g["idempotency_key"],
            }
            for g in state["goals"]
        ],
        "memories": [
            {
                "id": m["id"],
                "memory_type": m["memory_type"],
                "source": m["source"],
                "content": m["content"],
                "certainty": m["certainty"],
                "idempotency_key": m["idempotency_key"],
            }
            for m in state["memories"]
        ],
        "actions": [
            {
                "id": a["id"],
                "kind": a["kind"],
                "target": a["target"],
                "status": a["status"],
                "version": a["version"],
                "result": a.get("result"),
                "error": a.get("error"),
                "goal_id": a.get("goal_id"),
                "idempotency_key": a["idempotency_key"],
                "result_idempotency_key": a.get("result_idempotency_key"),
            }
            for a in state["actions"]
        ],
        "event_types": [e["event_type"] for e in state["events"]],
        "action_events": action_events,
        "outbox": outbox,
        "counts": dict(state["counts"]),
    }


# --------------------------------------------------------------------------- activities


@activity.defn
async def setup_activity(inp: PersistedActionInput) -> dict[str, Any]:
    """Register 枢机 (self:huiji) if needed, create the goal and memory."""
    from huiji_ledger.g1 import G1Store

    with G1Store(inp.store_url) as store:
        subject = store.bootstrap_huiji()
        goal = store.create_goal(
            f"{inp.run_key}:goal",
            inp.goal_title,
            subject_id=inp.subject_id,
            description=inp.goal_description,
        )
        memory = store.add_memory(
            idempotency_key=f"{inp.run_key}:memory",
            memory_type="experience",
            source=inp.memory_source,
            content=inp.memory_content,
            subject_id=inp.subject_id,
        )
    result = {
        "subject_id": subject["subject_id"],
        "subject_created": bool(subject.get("created")),
        "goal_id": goal["id"],
        "goal_replayed": bool(goal.get("replayed")),
        "memory_id": memory["id"],
        "memory_replayed": bool(memory.get("replayed")),
    }
    _info_line("setup_activity", inp, **result)
    return result


@activity.defn
async def propose_intent_activity(inp: PersistedActionInput, goal_id: str) -> dict[str, Any]:
    """Phase 1: write the action intent (idempotent) to real PostgreSQL."""
    from huiji_ledger.g1 import G1Store

    attempt = activity.info().attempt
    payload = dict(inp.action_payload)
    payload.update({"run_key": inp.run_key, "phase": "intent"})
    with G1Store(inp.store_url) as store:
        action = store.propose_action(
            inp.action_kind,
            inp.action_target,
            payload,
            idempotency_key=f"{inp.run_key}:action",
            subject_id=inp.subject_id,
            goal_id=goal_id,
        )
    committed = {
        "action_id": action["id"],
        "status": action["status"],
        "version": action["version"],
        "replayed": bool(action.get("replayed")),
        "activity_attempt": attempt,
    }
    _info_line("propose_intent_activity", inp, **committed, will_fail=bool(inp.fault_after_intent_commit and attempt == 1))
    if inp.fault_after_intent_commit and attempt == 1:
        raise RuntimeError(
            "g1-temporal-synthetic: worker lost after action intent commit before acknowledgement"
        )
    return committed


@activity.defn
async def execute_action_activity(
    inp: PersistedActionInput, goal_id: str, action_id: str
) -> dict[str, Any]:
    """Phase 2 (after the durable wait): record attempt, result and goal state."""
    from huiji_ledger.g1 import G1Store

    attempt_no = activity.info().attempt
    with G1Store(inp.store_url) as store:
        attempt = store.record_action_attempt(
            action_id,
            inp.adapter,
            external_ref=f"synthetic:{inp.run_key}",
            idempotency_key=f"{inp.run_key}:attempt",
        )
        outcome = store.record_action_result(
            action_id,
            "completed",
            {
                "summary": inp.result_summary,
                "run_key": inp.run_key,
                "synthetic": True,
                "resumed_after_restart": True,
            },
            idempotency_key=f"{inp.run_key}:result",
        )
        goal = None
        if inp.complete_goal:
            goal = store.update_goal(
                goal_id,
                idempotency_key=f"{inp.run_key}:goal-complete",
                status="completed",
            )
    committed = {
        "action_id": outcome["id"],
        "status": outcome["status"],
        "version": outcome["version"],
        "result": outcome.get("result"),
        "attempt_replayed": bool(attempt.get("replayed")),
        "result_replayed": bool(outcome.get("replayed")),
        "goal_id": goal["id"] if goal is not None else None,
        "goal_status": goal["status"] if goal is not None else None,
        "goal_version": goal["version"] if goal is not None else None,
        "goal_replayed": bool(goal.get("replayed")) if goal is not None else None,
        "activity_attempt": attempt_no,
    }
    _info_line("execute_action_activity", inp, **committed, will_fail=bool(inp.fault_after_result_commit and attempt_no == 1))
    if inp.fault_after_result_commit and attempt_no == 1:
        raise RuntimeError(
            "g1-temporal-synthetic: worker lost after action result commit before acknowledgement"
        )
    return committed


@activity.defn
async def readback_activity(inp: PersistedActionInput) -> dict[str, Any]:
    """Read authoritative state back from PostgreSQL and verify the event chain."""
    from huiji_ledger.g1 import G1Store

    with G1Store(inp.store_url) as store:
        state = store.read_subject_state(inp.subject_id)
        chain = store.verify_event_chain(inp.subject_id)
    action = next(
        (a for a in state["actions"] if a["idempotency_key"] == f"{inp.run_key}:action"),
        None,
    )
    if action is None:
        raise RuntimeError("g1-temporal-synthetic: action row missing on readback")
    summary = _state_summary(state, action["id"])
    summary["event_chain"] = {
        "ok": bool(chain["ok"]),
        "count": chain["count"],
        "head_seq": chain["head_seq"],
        "head_hash": chain["head_hash"],
        "errors": list(chain.get("errors") or []),
    }
    _info_line("readback_activity", inp, counts=summary["counts"], chain_ok=summary["event_chain"]["ok"])
    return summary


# --------------------------------------------------------------------------- workflow


@workflow.defn(name="huiji.g1.PersistedActionWorkflow")
class PersistedActionWorkflow:
    """Durable wait between intent and result; state lives in Temporal history."""

    def __init__(self) -> None:
        self._resumed = False

    @workflow.signal
    def resume(self) -> None:
        self._resumed = True

    @workflow.run
    async def run(self, inp: PersistedActionInput) -> PersistedActionResult:
        info = workflow.info()
        retry = RetryPolicy(
            initial_interval=timedelta(milliseconds=300),
            backoff_coefficient=2.0,
            maximum_interval=timedelta(seconds=2),
            maximum_attempts=4,
        )
        common = {
            "start_to_close_timeout": timedelta(seconds=60),
            "retry_policy": retry,
        }
        setup = await workflow.execute_activity(setup_activity, inp, **common)
        phase1 = await workflow.execute_activity(
            propose_intent_activity, args=[inp, setup["goal_id"]], **common
        )

        # Durable wait: persisted timer + external signal.  The worker and the
        # dev server may both die here; the same run resumes afterwards.
        self._resumed = False
        # NOTE: temporalio's workflow.wait_condition returns None on success
        # and raises asyncio.TimeoutError on timer expiry (it does not return
        # a boolean).  Verified against the installed 1.38.0 SDK source.
        timed_out = False
        if inp.wait_seconds and inp.wait_seconds > 0:
            try:
                await workflow.wait_condition(
                    lambda: self._resumed,
                    timeout=timedelta(seconds=inp.wait_seconds),
                )
            except asyncio.TimeoutError:
                timed_out = True
        else:
            await workflow.wait_condition(lambda: self._resumed)
        resumed_by_signal = (not timed_out) and self._resumed

        phase2 = await workflow.execute_activity(
            execute_action_activity,
            args=[inp, setup["goal_id"], phase1["action_id"]],
            **common,
        )
        readback = await workflow.execute_activity(readback_activity, inp, **common)
        return PersistedActionResult(
            workflow_id=workflow.info().workflow_id,
            run_id=workflow.info().run_id,
            first_run_id=workflow.info().first_execution_run_id,
            task_queue=workflow.info().task_queue,
            subject_id=setup["subject_id"],
            goal_id=setup["goal_id"],
            memory_id=setup["memory_id"],
            action_id=phase1["action_id"],
            setup=setup,
            phase1=phase1,
            phase2=phase2,
            readback=readback,
            resumed_by_signal=resumed_by_signal,
            timed_out=timed_out,
            workflow_status="COMPLETED",
        )


# --------------------------------------------------------------------------- runtime driver


async def run_worker(client: Any, task_queue: str) -> Any:
    """Create (not start) a Worker bound to the G1 workflow and activities."""
    from temporalio.worker import Worker

    return Worker(
        client,
        task_queue=task_queue,
        workflows=[PersistedActionWorkflow],
        activities=[
            setup_activity,
            propose_intent_activity,
            execute_action_activity,
            readback_activity,
        ],
    )


def input_as_dict(inp: PersistedActionInput) -> dict[str, Any]:
    return asdict(inp)


__all__ = [
    "PersistedActionInput",
    "PersistedActionResult",
    "PersistedActionWorkflow",
    "setup_activity",
    "propose_intent_activity",
    "execute_action_activity",
    "readback_activity",
    "run_worker",
    "input_as_dict",
]
