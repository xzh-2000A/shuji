"""G2 目标：注册、读取、期限与资源约束的持久事件载荷。"""
from __future__ import annotations
from ..models import SUBJECT_ID, iso, parse_time, uid

def new_goal(*, title: str, priority: float, due_at: str | None, required_memory_mb: float, now, goal_id: str | None = None, source_ref: str | None = None) -> dict:
    if due_at:
        parse_time(due_at)
    goal = {"subject_id": SUBJECT_ID, "goal_id": goal_id or uid("goal"), "title": title, "priority": float(priority), "due_at": due_at, "required_memory_mb": float(required_memory_mb), "status": "active", "created_at": iso(now), "layer": "goal"}
    if source_ref:
        # 目标来自哪条真实记录/材料（来源锚点，不改变目标本身）。
        goal["source_ref"] = source_ref
    return goal
