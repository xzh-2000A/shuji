from __future__ import annotations
from typing import Any
from huiji_ledger import G1Store, HUIJI_ID
from .models import SUBJECT_ID, uid, iso

class KernelEventStore:
    """G2 状态统一写入 G1 既有 PostgreSQL 事件/outbox 账本，不另造数据库或扁平文件。"""
    def __init__(self, ledger: G1Store, subject_id: str = HUIJI_ID) -> None:
        if subject_id != SUBJECT_ID:
            raise ValueError("G2 subject must be self:huiji")
        if not isinstance(ledger, G1Store):
            raise TypeError("ledger must be huiji_ledger.G1Store")
        self.ledger = ledger
        self.subject_id = subject_id
        ledger.read_subject_state(subject_id)

    def append(self, event_type: str, payload: dict[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        body = dict(payload)
        body.setdefault("subject_id", self.subject_id)
        key = idempotency_key or f"g2:{event_type}:{uid('k')}"
        event = self.ledger.write_event(event_type, body, subject_id=self.subject_id, aggregate_type="kernel", aggregate_id=body.get("record_id") or body.get("goal_id") or body.get("cycle_id"), idempotency_key=key, outbox=True)
        result = dict(event)
        result.setdefault("event_type", event_type)
        result.setdefault("payload", body)
        return result

    def events(self, event_type: str | None = None) -> list[dict[str, Any]]:
        rows = self.ledger.list_events(self.subject_id, aggregate_type="kernel", ascending=True)
        return [dict(r) for r in rows if event_type is None or r.get("event_type") == event_type]
