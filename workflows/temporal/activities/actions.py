"""G3 Temporal activities for the persisted action pipeline
(baseline path workflows/temporal/activities/).

Every activity opens the real G1Store from ``HUIJI_G3_DB_URL`` (worker env),
uses the real adapters under ``services/actions/src/huiji_actions`` and appends
its facts to the ledger. Activities never retry a side effect by themselves;
the workflow retry policy for execution is deliberately ``maximum_attempts=1``.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from temporalio import activity

PROJECT_ROOT = Path(__file__).resolve().parents[3]
for _part in (
    PROJECT_ROOT / "services" / "actions" / "src",
    PROJECT_ROOT / "integrations" / "policy_opena",
):
    _text = str(_part)
    if _text not in sys.path:
        sys.path.insert(0, _text)


def _db_url() -> str:
    url = os.environ.get("HUIJI_G3_DB_URL", "")
    if not url:
        raise RuntimeError("HUIJI_G3_DB_URL is required for G3 action activities")
    return url


def _world_root() -> str:
    root = os.environ.get("HUIJI_G3_WORLD_ROOT", "")
    if not root:
        raise RuntimeError("HUIJI_G3_WORLD_ROOT is required for G3 action activities")
    return root


def _store():
    from huiji_ledger.g1 import G1Store

    return G1Store(_db_url())


def _policy():
    from adapter import OPENFGA_MODEL_PATH, OpenFgaClient, OpaClient, PolicyEngine

    fga = OpenFgaClient(
        base_url=os.environ.get("HUIJI_G3_OPENFGA_URL", "http://127.0.0.1:8080"),
        store_name=os.environ.get("HUIJI_G3_OPENFGA_STORE", "huiji-g3"),
    )
    fga.store_id = os.environ.get("HUIJI_G3_OPENFGA_STORE_ID") or fga.ensure_store()
    model_id = os.environ.get("HUIJI_G3_OPENFGA_MODEL_ID")
    if not model_id:
        import json

        # Optional explicit fallback for tests that did not pass env ids.
        model_path = Path(os.environ.get("HUIJI_G3_OPENFGA_MODEL_FILE", str(OPENFGA_MODEL_PATH)))
        if model_path.exists():
            data = json.loads(model_path.read_text(encoding="utf-8"))
            body = fga._request("POST", f"/stores/{fga.store_id}/authorization-models", data)
            model_id = str(body["authorization_model_id"])
        else:
            model_id = fga.write_model()
    fga.model_id = model_id
    engine = PolicyEngine(fga=fga, opa=OpaClient())
    engine._version = {"openfga_store_id": fga.store_id, "openfga_model_id": fga.model_id, "openfga_url": fga.base_url, "opa_version": {"version": engine.opa.version().get("version")}, "policy_dir": str(engine.opa.policy_dir)}
    return engine


def _executor():
    from huiji_actions.executor import SandboxExecutor

    runtime = os.environ.get("HUIJI_G3_SANDBOX_RUNTIME") or None
    return SandboxExecutor(runtime_dir=runtime)


def _world_adapter(executor):
    from huiji_actions.adapters.world import WorldAdapter

    return WorldAdapter(executor, _world_root())


def _mcp_adapter(executor):
    from huiji_actions.adapters.mcp import McpWorldAdapter

    return McpWorldAdapter(executor, _world_root())


def _device_adapter():
    from huiji_actions.adapters.device import DeviceAdapter

    return DeviceAdapter()


def _adapter_for(executor, action: dict[str, Any]):
    kind = action.get("kind", "")
    if kind.startswith("world."):
        return _world_adapter(executor)
    if kind.startswith("mcp."):
        return _mcp_adapter(executor)
    if kind == "device.read":
        return _device_adapter()
    raise ValueError(f"no G3 adapter registered for kind={kind}")


@activity.defn(name="huiji.g3.AuthorizeAction")
def authorize_action_activity(payload: dict) -> dict:
    from huiji_actions.authorization import authorize_action

    store = _store()
    try:
        return authorize_action(store, _policy(), str(payload["action_id"]))
    finally:
        store.close()


@activity.defn(name="huiji.g3.ExecuteAction")
def execute_action_activity(payload: dict) -> dict:
    from huiji_actions.executor import execute_action

    store = _store()
    try:
        action = store.get_action(str(payload["action_id"]))
        executor = _executor()
        adapter = _adapter_for(executor, action)
        result = execute_action(store, adapter, str(payload["action_id"]))
        # Strip large non-JSON-safe fields is unnecessary; raw stdout excerpts are strings.
        return result
    finally:
        store.close()


@activity.defn(name="huiji.g3.ReadbackAction")
def readback_action_activity(payload: dict) -> dict:
    from huiji_actions.readback import readback_action

    store = _store()
    try:
        return readback_action(store, _world_root(), str(payload["action_id"]), suffix=payload.get("suffix"), source=payload.get("source", "temporal.readback"))
    finally:
        store.close()


@activity.defn(name="huiji.g3.ReconcileAction")
def reconcile_action_activity(payload: dict) -> dict:
    from huiji_actions.reconciliation import reconcile_action

    store = _store()
    try:
        return reconcile_action(store, str(payload["action_id"]), notes=payload.get("notes"), cause=payload.get("cause"))
    finally:
        store.close()


@activity.defn(name="huiji.g3.RevokeAction")
def revoke_action_activity(payload: dict) -> dict:
    from huiji_actions.authorization import revoke_action

    store = _store()
    try:
        return revoke_action(store, _policy(), str(payload["action_id"]), reason=str(payload.get("reason", "revoked")), revoked_by=str(payload.get("revoked_by", "self:huiji")))
    finally:
        store.close()


G3_ACTIVITIES = [
    authorize_action_activity,
    execute_action_activity,
    readback_action_activity,
    reconcile_action_activity,
    revoke_action_activity,
]

__all__ = ["G3_ACTIVITIES", "authorize_action_activity", "execute_action_activity", "readback_action_activity", "reconcile_action_activity", "revoke_action_activity"]
