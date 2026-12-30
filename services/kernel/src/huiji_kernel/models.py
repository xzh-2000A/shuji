from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any
import uuid
from datetime import datetime, timezone

SUBJECT_ID = "self:huiji"

def uid(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"

def iso(value: datetime | None = None) -> str:
    value = value or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

def parse_time(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)
    return result.astimezone(timezone.utc)

@dataclass
class Goal:
    goal_id: str
    title: str
    priority: float
    due_at: str | None = None
    required_memory_mb: float = 0.0
    status: str = "active"
    subject_id: str = SUBJECT_ID
    recorded_at: str = field(default_factory=iso)

@dataclass
class Observation:
    record_id: str
    signal: str
    content: str
    source: str
    occurred_at: str
    subject_id: str = SUBJECT_ID
    layer: str = "observation"
