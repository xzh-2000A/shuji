"""G3 persisted action pipeline (baseline path workflows/temporal/workflows/action_pipeline.py).

Temporal workflow around the real action services:
  authorize (OpenFGA relation + OPA conditions) -> optional confirmation window
  -> execute once (maximum_attempts=1) -> independent readback -> reconcile.

Signals:
  confirm()  - grant a high-risk / confirmation-required intent
  revoke(reason) - withdraw the action before/during the pipeline; OpenFGA
                   relation is removed by the revoke activity and no side effect
                   is executed when the revocation arrives before execution.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

# Activities import huiji_actions / huiji_ledger / policy engines (non-deterministic
# stdlib usage). They are executed outside the workflow sandbox, so the import is
# declared pass-through for Temporal's workflow sandbox; only activity names are used here.
with workflow.unsafe.imports_passed_through():
    from workflows.temporal.activities.actions import (
        authorize_action_activity,
        execute_action_activity,
        readback_action_activity,
        reconcile_action_activity,
        revoke_action_activity,
    )


@dataclass
class ActionPipelineInput:
    action_id: str
    confirmation_timeout_seconds: float = 30.0
    execute_timeout_seconds: float = 45.0
    require_confirmation: bool = False


def _activity_retry(max_attempts: int = 3) -> RetryPolicy:
    return RetryPolicy(initial_interval=timedelta(milliseconds=300), backoff_coefficient=2.0, maximum_interval=timedelta(seconds=2), maximum_attempts=max_attempts)


@workflow.defn(name="huiji.g3.ActionPipeline")
class ActionPipelineWorkflow:
    def __init__(self) -> None:
        self._confirmed = False
        self._revoked = False
        self._revoke_reason = "revoked_by_signal"

    @workflow.signal
    def confirm(self) -> None:
        self._confirmed = True

    @workflow.signal
    def revoke(self, reason: str = "revoked_by_signal") -> None:
        self._revoked = True
        self._revoke_reason = reason

    @workflow.query
    def state(self) -> dict[str, Any]:
        return {"confirmed": self._confirmed, "revoked": self._revoked, "revoke_reason": self._revoke_reason}

    async def _withdraw(self, action_id: str, reason: str, *, cause: str = "revoked") -> dict[str, Any]:
        revoke_result = await workflow.execute_activity(
            revoke_action_activity,
            {"action_id": action_id, "reason": reason},
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_activity_retry(2),
        )
        reconciliation = await workflow.execute_activity(
            reconcile_action_activity,
            {"action_id": action_id, "notes": "action withdrawn before any execution attempt; OpenFGA relation removed; no receipt or side effect recorded", "cause": cause},
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_activity_retry(2),
        )
        return {
            "action_id": action_id,
            "executed": False,
            "workflow_status": "cancelled",
            "revocation": revoke_result,
            "reconciliation": reconciliation,
            "reconciliation_id": reconciliation.get("reconciliation_id"),
            "readback_id": None,
            "receipt_id": None,
        }

    @workflow.run
    async def run(self, inp: ActionPipelineInput) -> dict[str, Any]:
        info = workflow.info()
        action_id = str(inp.action_id)
        base: dict[str, Any] = {
            "action_id": action_id,
            "workflow_id": info.workflow_id,
            "run_id": info.run_id,
            "subject_id": "self:huiji",
            "executed": False,
        }
        decision = await workflow.execute_activity(
            authorize_action_activity,
            {"action_id": action_id},
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_activity_retry(3),
        )
        effect = decision.get("effect")
        base["decision"] = decision
        base["authorization_id"] = decision.get("authorization_id")
        base["effect"] = effect
        if effect == "deny":
            return {
                **base,
                "workflow_status": "denied",
                "final_status": "denied",
                "executed": False,
                "workflow_status_note": "authorization denied by OpenFGA/OPA; no attempt, receipt or world change",
            }
        if self._revoked:
            withdrawn = await self._withdraw(action_id, self._revoke_reason)
            return {**base, **withdrawn, "effect": effect, "final_status": "cancelled"}
        if effect == "require_confirmation" or inp.require_confirmation:
            remaining = float(inp.confirmation_timeout_seconds)
            if remaining > 0:
                try:
                    await workflow.wait_condition(lambda: self._confirmed or self._revoked, timeout=timedelta(seconds=remaining))
                except asyncio.TimeoutError:
                    pass
            if self._revoked:
                withdrawn = await self._withdraw(action_id, self._revoke_reason)
                return {**base, **withdrawn, "final_status": "cancelled"}
            if not self._confirmed:
                withdrawn = await self._withdraw(action_id, "confirmation_timeout", cause="revoked")
                return {**base, **withdrawn, "final_status": "cancelled", "workflow_status": "confirmation_timeout_cancelled"}
        elif effect != "allow":
            return {**base, "workflow_status": "denied", "final_status": "denied", "executed": False}

        # Execute at most once. The activity may itself return a receipt with stage
        # unknown/timeout or partial_success; any activity-level failure is treated
        # as unknown outcome and never retried automatically.
        try:
            execution = await workflow.execute_activity(
                execute_action_activity,
                {"action_id": action_id},
                start_to_close_timeout=timedelta(seconds=float(inp.execute_timeout_seconds)),
                retry_policy=_activity_retry(1),
            )
        except ActivityError as exc:
            execution = {
                "executed": False,
                "replayed": False,
                "receipt": {"stage": "unknown", "raw_status": "activity_failed", "detail": f"{type(exc).__name__}: {exc}"},
                "raw_status": "activity_failed",
                "activity_error": {"type": type(exc).__name__, "cause_type": type(getattr(exc, "cause", None)).__name__, "message": str(exc)[:1200]},
            }
        base["executed"] = bool(execution.get("executed", False))
        base["execution"] = execution
        base["attempt"] = execution.get("attempt")
        base["raw_status"] = execution.get("raw_status")
        base["receipt"] = execution.get("receipt")
        base["receipt_id"] = (execution.get("receipt") or {}).get("receipt_id")

        readback = await workflow.execute_activity(
            readback_action_activity,
            {"action_id": action_id, "source": "temporal.action_pipeline"},
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_activity_retry(3),
        )
        reconciliation = await workflow.execute_activity(
            reconcile_action_activity,
            {"action_id": action_id},
            start_to_close_timeout=timedelta(seconds=60),
            retry_policy=_activity_retry(3),
        )
        base["readback"] = readback
        base["reconciliation"] = reconciliation
        base["readback_id"] = readback.get("readback_id")
        base["reconciliation_id"] = reconciliation.get("reconciliation_id")
        base["final_status"] = reconciliation.get("status")
        base["workflow_status"] = "completed"
        return base


__all__ = ["ActionPipelineInput", "ActionPipelineWorkflow"]
