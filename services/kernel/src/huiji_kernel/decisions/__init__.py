"""G2 决定：采用审议层（模型候选）选出的候选，持久化为可追查决定。

selected_by / deliberation_real_model_call 如实来自审议记录与模型元数据：
只有审议记录标明 real_model_call=True（模型调用方声明并经其校验）时才记为 model_deliberation；
测试替身（real_call=False）记为 scripted_test_double，不冒充真实模型决定。
"""
from __future__ import annotations

from datetime import datetime

from ..models import iso, uid


def build_decision(attention: dict, event: dict, appraisal: dict, deliberation: dict | None = None, now: datetime | None = None) -> dict:
    selected = attention.get("selected")
    candidate = (deliberation or {}).get("candidate") if deliberation else None
    if isinstance(candidate, dict) and "action" in candidate:
        action = candidate.get("action")
        goal_id = candidate.get("goal_id")
        option_id = candidate.get("option_id")
    else:
        if selected is None:
            action, goal_id = "idle", None
        elif event.get("goal_id") == selected:
            action, goal_id = "attend_selected_goal", selected
        else:
            action, goal_id = "continue_selected_goal", selected
        option_id = None
    chosen = next((c for c in attention.get("candidates", []) if c.get("goal_id") == goal_id), None)
    top = next((c for c in attention.get("candidates", []) if c.get("goal_id") == selected), None)
    record = {
        "decision_id": uid("decision"),
        "action": action,
        "goal_id": goal_id,
        "option_id": option_id,
        "event_id": event.get("record_id"),
        "salience": (chosen or top or {}).get("score") if attention.get("candidates") else None,
        "created_at": iso(now),
    }
    if deliberation:
        real_model_call = bool(deliberation.get("real_model_call"))
        record.update(
            {
                "selected_by": "model_deliberation" if real_model_call else "scripted_test_double",
                "model_choice": deliberation.get("model_choice"),
                "rationale": deliberation.get("rationale"),
                "confidence": deliberation.get("confidence"),
                "model_name": (deliberation.get("model") or {}).get("name"),
                "deliberation_real_model_call": bool(deliberation.get("real_model_call")),
            }
        )
    return record
