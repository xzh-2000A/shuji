"""G3 receipt/readback reconciliation (baseline path
services/actions/src/huiji_actions/reconciliation.py).

The reconciliation status is derived from the persisted receipt stage plus
independent readback, never from an optimistic receipt alone.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Mapping

from huiji_ledger.g1 import G1Store


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _events(store: G1Store, action_id: str, event_type: str) -> list[dict[str, Any]]:
    return [e for e in store.list_events(aggregate_type="action") if e.get("aggregate_id") == str(action_id) and e.get("event_type") == event_type]


def reconcile_action(
    store: G1Store,
    action_id: str,
    *,
    readback: Mapping[str, Any] | None = None,
    notes: str | None = None,
    cause: str | None = None,
) -> dict[str, Any]:
    """Append g3.reconciliation and write the corresponding G1 action result."""
    action = store.get_action(action_id)
    receipt_events = _events(store, str(action_id), "g3.receipt")
    receipt_payload = dict(receipt_events[-1]["payload"]) if receipt_events else {}
    receipt = dict(receipt_payload.get("receipt") or {})
    stage = receipt.get("stage")
    readback_events = _events(store, str(action_id), "g3.readback")
    if readback is None:
        readback = dict(readback_events[-1]["payload"]) if readback_events else None
    readback_id = readback.get("readback_id") if isinstance(readback, Mapping) else None
    matched = readback.get("matched") if isinstance(readback, Mapping) else None
    differences = list(readback.get("differences", [])) if isinstance(readback, Mapping) else []

    if cause == "revoked":
        status = "cancelled"
        default_notes = "action revoked before any execution attempt; OpenFGA relation removed; world must be unchanged"
    elif stage in ("unknown", "delivery_unknown", "response_lost") or receipt.get("raw_status") in ("timeout", "transport_timeout", "worker_error"):
        if matched is True:
            status = "matched"
            default_notes = "receipt outcome was unknown; later independent readback shows the intended world change; no automatic retry was performed"
        else:
            status = "unknown"
            default_notes = "receipt outcome unknown and independent readback does not yet confirm the intended change; recorded as unknown and not retried"
    elif stage == "partial_success":
        status = "partial"
        default_notes = "worker reported partial success; independent readback confirms which artifacts changed and which did not"
    elif stage == "failed":
        status = "failed"
        default_notes = "execution failed; independent readback compared expected state with observed state"
    elif receipt.get("raw_status") == "worker_error":
        status = "unknown" if differences else "failed"
        default_notes = "worker produced no parseable result; outcome treated as unknown without retry"
    elif matched is True:
        status = "matched"
        default_notes = "independent readback confirms all expected world/device state"
    elif matched is False:
        status = "failed"
        default_notes = "receipt reported success but independent readback differs from expected state"
    else:
        status = "unknown"
        default_notes = "no usable readback; outcome unknown"

    reconciliation_id = "recon-" + uuid.uuid4().hex
    record = {
        "reconciliation_id": reconciliation_id,
        "action_id": str(action["id"]),
        "intent_id": str(action["id"]),
        "attempt_id": str(action["id"]) + ":attempt",
        "subject_id": action["subject_id"],
        "status": status,
        "reconciled_at": _now_iso(),
        "readback_id": readback_id,
        "receipt_id": receipt.get("receipt_id"),
        "receipt_stage": stage,
        "readback_matched": matched,
        "differences": differences,
        "notes": notes or default_notes,
        "cause": cause,
        "layer": "reconciliation",
    }
    event = store.write_event(
        "g3.reconciliation",
        record,
        subject_id=action["subject_id"],
        aggregate_type="action",
        aggregate_id=str(action["id"]),
        idempotency_key=None,
    )

    g1_status = {
        "matched": "completed",
        "failed": "failed",
        "cancelled": "cancelled",
        "unknown": "unknown",
        "partial": "unknown",
    }[status]
    result_value = {
        "reconciliation_id": reconciliation_id,
        "reconciliation_status": status,
        "readback_id": readback_id,
        "receipt_id": receipt.get("receipt_id"),
        "readback_matched": matched,
        "differences": differences,
    }
    error = None if status in ("matched", "cancelled", "partial") else "; ".join(differences)[:2000] or receipt.get("detail")
    if stage == "unknown" or status == "unknown":
        error = error or "outcome_unknown_no_retry"
    result = store.record_action_result(
        str(action["id"]),
        g1_status,
        result=result_value,
        error=error,
        idempotency_key=f"g3:result:{action['id']}:{reconciliation_id}",
    )
    return {**record, "event_id": event["id"], "seq": event.get("seq"), "g1_action_status": result.get("status"), "g1_result_event": result.get("event_id")}


__all__ = ["reconcile_action"]
