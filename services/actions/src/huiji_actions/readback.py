"""Independent readback of the world/device state after an action (baseline
path services/actions/src/huiji_actions/readback.py).

Readback never trusts the receipt: it re-reads the filesystem or device APIs
directly and compares against the intent's expected state.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from huiji_actions.adapters.device import read_device_snapshot
from huiji_actions.adapters.world import expected_world_state
from huiji_ledger.g1 import G1Store


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _latest_event(store: G1Store, action_id: str, event_type: str) -> dict[str, Any] | None:
    events = [e for e in store.list_events(aggregate_type="action") if e.get("aggregate_id") == str(action_id) and e.get("event_type") == event_type]
    return events[-1] if events else None


def observe_world(root: str | Path, action: Mapping[str, Any]) -> dict[str, Any]:
    """Direct filesystem observation outside the sandbox; no receipt fields consulted."""
    root_path = Path(root).resolve()
    expected = expected_world_state(action)["files"]
    observed: dict[str, Any] = {}
    differences: list[str] = []
    for rel, exp in expected.items():
        if any(part == ".." for part in Path(rel).parts) or Path(rel).is_absolute():
            continue
        target = root_path / Path(rel)
        present = target.is_file()
        entry: dict[str, Any] = {"present": present}
        if present:
            raw = target.read_bytes()
            entry.update({"size": len(raw), "sha256": _sha256(raw), "content": raw.decode("utf-8", errors="replace"), "mtime_ns": target.stat().st_mtime_ns})
        observed[rel] = entry
        if bool(exp.get("present")) != present:
            differences.append(f"{rel}: expected present={bool(exp.get('present'))} observed present={present}")
        elif present and "content" in exp and entry["content"] != exp["content"]:
            differences.append(f"{rel}: expected sha256={_sha256(str(exp['content']).encode('utf-8'))} observed sha256={entry['sha256']}")
        elif not present and "content" in exp and exp.get("present") is False:
            pass
    return {"observer": "filesystem.direct_read", "observed_at": _now_iso(), "world_root": str(root_path), "observed_state": {"files": observed}, "differences": tuple(differences), "matched": not differences}


def readback_action(store: G1Store, world_root: str | Path, action_id: str, *, suffix: str | None = None, source: str = "readback") -> dict[str, Any]:
    """Persist a WorldReadback-shaped g3.readback event based on fresh direct observation."""
    action = store.get_action(action_id)
    receipt_event = _latest_event(store, str(action_id), "g3.receipt")
    receipt_payload = dict(receipt_event["payload"]) if receipt_event else {}
    attempt_payload = dict(receipt_payload.get("attempt") or {})
    kind = action.get("kind", "")
    readback_id = "readback-" + uuid.uuid4().hex
    if kind == "device.read":
        snap = read_device_snapshot()
        sent = attempt_payload.get("snapshot") or {}
        diffs: list[str] = []
        for key in ("ac_line_status", "battery_flag", "battery_life_percent"):
            if (sent.get("power") or {}).get(key) != snap["power"].get(key):
                diffs.append(f"power.{key}: receipt={((sent.get('power') or {}).get(key))} readback={snap['power'].get(key)}")
        for key in ("horizontal_resolution", "vertical_resolution", "bits_per_pixel"):
            if (sent.get("display") or {}).get(key) != snap["display"].get(key):
                diffs.append(f"display.{key}: receipt={((sent.get('display') or {}).get(key))} readback={snap['display'].get(key)}")
        obs_state = {**snap, "receipt_snapshot": sent}
        matched = not diffs
        differences = tuple(diffs)
        observer = snap["observer"]
        observed_at = snap["observed_at"]
    else:
        obs = observe_world(world_root, action)
        obs_state = obs["observed_state"]
        matched = bool(obs["matched"])
        differences = obs["differences"]
        observer = obs["observer"]
        observed_at = obs["observed_at"]
    readback = {
        "readback_id": readback_id,
        "attempt_id": str(action_id) + ":attempt",
        "intent_id": str(action_id),
        "action_id": str(action_id),
        "subject_id": action["subject_id"],
        "observed_at": observed_at,
        "observer": observer,
        "matched": matched,
        "observed_state": obs_state,
        "differences": list(differences),
        "receipt_id": receipt_payload.get("receipt", {}).get("receipt_id") if isinstance(receipt_payload.get("receipt"), dict) else None,
        "source": source,
        "layer": "readback",
    }
    event = store.write_event(
        "g3.readback",
        readback,
        subject_id=action["subject_id"],
        aggregate_type="action",
        aggregate_id=str(action["id"]),
        idempotency_key=None if suffix else f"g3:readback:{action['id']}:{readback_id}",
    )
    return {**readback, "event_id": event["id"], "seq": event.get("seq")}


__all__ = ["observe_world", "readback_action"]
