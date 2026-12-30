"""G3 relationship + conditional authorization over G1 action intents.

OpenFGA decides whether the subject's relation on the specific action exists;
OPA decides whether purpose/deadline/revocation/risk permit execution. Every
decision is appended to the G1 ledger as a ``g3.policy_decision`` event.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from huiji_ledger.g1 import HUIJI_ID, G1Store

PURPOSE_BY_KIND = {
    "world.write": "world.artifact.write",
    "world.batch": "world.batch.write",
    "world.slow_write": "world.artifact.write",
    "world.write_then_slow": "world.artifact.write",
    "mcp.write_artifact": "mcp.world.write",
    "mcp.list_tools": "mcp.world.write",
    "device.read": "device.state.read",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def action_events(store: G1Store, action_id: str, event_type: str) -> list[dict[str, Any]]:
    events = store.list_events(aggregate_type="action")
    return [e for e in events if e.get("aggregate_id") == str(action_id) and e.get("event_type") == event_type]


def is_revoked(store: G1Store, action_id: str) -> bool:
    return bool(action_events(store, action_id, "g3.revoked"))


def authorize_action(store: G1Store, policy: Any, action_id: str) -> dict[str, Any]:
    """Evaluate the real OpenFGA relation + OPA policy for an action intent."""
    action = store.get_action(action_id)
    if action.get("subject_id") != HUIJI_ID:
        raise ValueError(f"unexpected subject for G3 action: {action.get('subject_id')}")
    payload = dict(action.get("payload") or {})
    kind = action.get("kind", "")
    purpose = payload.get("purpose") or PURPOSE_BY_KIND.get(kind, "")
    created = _parse(action["created_at"]) if isinstance(action.get("created_at"), str) else utcnow()
    deadline_seconds = int(payload.get("deadline_seconds", 300))
    expires_at = payload.get("expires_at") or iso(created + timedelta(seconds=deadline_seconds))
    if isinstance(payload.get("expires_in_seconds"), (int, float)):
        expires_at = iso(utcnow() + timedelta(seconds=float(payload["expires_in_seconds"])))
    risk = payload.get("risk", "low")
    revoked = bool(payload.get("revoked_at_authorization", False)) or is_revoked(store, action_id)
    decision = policy.evaluate(
        subject_id=action["subject_id"],
        action_id=str(action["id"]),
        purpose=purpose,
        expires_at=expires_at,
        revoked=revoked,
        risk=risk,
    )
    authorization_id = "authz-" + uuid.uuid4().hex
    decided_at = iso(utcnow())
    record = {
        "authorization_id": authorization_id,
        "intent_id": str(action["id"]),
        "action_id": str(action["id"]),
        "subject_id": action["subject_id"],
        "effect": decision["effect"],
        "reasons": decision["reasons"],
        "conditions": decision["conditions"],
        "policy_version": decision["policy_version"],
        "decided_at": decided_at,
        "expires_at": expires_at,
        "purpose": purpose,
        "risk": risk,
        "revoked": revoked,
        "relation": decision["relation"],
        "opa_input": decision.get("input"),
        "backend": decision.get("backend"),
        "layer": "authorization",
    }
    # The same evaluated state replays the same decision event; a changed state
    # (e.g. relation revoked, different risk/purpose) is a new decision record.
    state_key = _sha256({
        "effect": decision["effect"], "reasons": decision["reasons"], "conditions": decision["conditions"],
        "relation_allowed": decision["relation"]["allowed"], "revoked": revoked, "risk": risk,
        "purpose": purpose, "expires_at": expires_at,
    })[:16]
    event = store.write_event(
        "g3.policy_decision",
        record,
        subject_id=action["subject_id"],
        aggregate_type="action",
        aggregate_id=str(action["id"]),
        idempotency_key=f"g3:policy:{action['id']}:{state_key}",
    )
    return {**record, "event_id": event["id"], "seq": event.get("seq"), "intent_digest": _sha256({"kind": kind, "target": action.get("target"), "payload": payload})}


def revoke_action(store: G1Store, policy: Any, action_id: str, *, reason: str, revoked_by: str = HUIJI_ID) -> dict[str, Any]:
    """Withdraw an action: remove the OpenFGA relation, append g3.revoked, cancel the action."""
    action = store.get_action(action_id)
    relation = None
    try:
        relation = policy.revoke_relation(action["subject_id"], str(action["id"]))
    except Exception as exc:  # still record the revocation intent even if the tuple was already gone
        relation = {"error": f"{type(exc).__name__}: {exc}"}
    relation_after = policy.check_relation(action["subject_id"], str(action["id"]))
    revoked = {
        "revocation_id": "revoke-" + uuid.uuid4().hex,
        "action_id": str(action["id"]),
        "intent_id": str(action["id"]),
        "subject_id": action["subject_id"],
        "reason": reason,
        "revoked_by": revoked_by,
        "revoked_at": iso(utcnow()),
        "removed_tuple": relation,
        "relation_after": relation_after,
        "layer": "revocation",
    }
    event = store.write_event(
        "g3.revoked",
        revoked,
        subject_id=action["subject_id"],
        aggregate_type="action",
        aggregate_id=str(action["id"]),
        idempotency_key=None,
    )
    receipts = action_events(store, str(action["id"]), "g3.receipt")
    attempts = action_events(store, str(action["id"]), "action.attempted")
    result = None
    if not attempts and not receipts:
        result = store.record_action_result(
            str(action["id"]),
            "cancelled",
            result={"status": "cancelled", "reason": "revoked", "revocation_id": revoked["revocation_id"], "revoked_at": revoked["revoked_at"]},
            error=None,
            idempotency_key=f"g3:cancelled:{action['id']}",
        )
    return {**revoked, "event_id": event["id"], "seq": event.get("seq"), "action_result": result, "attempts_count": len(attempts)}


__all__ = ["PURPOSE_BY_KIND", "action_events", "authorize_action", "is_revoked", "iso", "revoke_action", "utcnow"]
