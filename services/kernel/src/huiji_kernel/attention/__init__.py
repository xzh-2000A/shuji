"""G2 注意选择：真实资源、真实期限、目标评价与反思修订共同影响进入审议的对象。

每个未入选/被排除的目标都给出可核对的理由（excluded），不仅记录选中项。
"""
from __future__ import annotations

from datetime import datetime, timezone

WEIGHTS = {"priority": 0.4, "appraisal": 0.45, "urgency": 0.15}


def _parse_due(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def allocate(
    goals: list[dict],
    event_goal_id: str | None,
    appraisal: dict,
    resources: dict,
    now: datetime,
    revisions: list[dict] | None = None,
) -> dict:
    revisions = revisions or []
    active_revisions = [r for r in revisions if r.get("status", "active") == "active" and r.get("kind") == "priority_adjustment"]
    candidates: list[dict] = []
    excluded: list[dict] = []
    available_memory = float(resources.get("available_memory_mb", 0.0) or 0.0)
    signal = appraisal.get("signal")

    for g in goals:
        gid = g.get("goal_id")
        title = g.get("title", "")
        if g.get("status") != "active":
            excluded.append({"goal_id": gid, "title": title, "reason": "inactive_goal", "detail": f"status={g.get('status')}"})
            continue
        if g.get("due_at"):
            due = _parse_due(g["due_at"])
            if due <= now:
                excluded.append({"goal_id": gid, "title": title, "reason": "deadline_expired", "detail": f"due_at={g['due_at']} <= now={_iso(now)}"})
                continue
        required_memory = float(g.get("required_memory_mb", 0.0) or 0.0)
        if required_memory > available_memory:
            excluded.append({"goal_id": gid, "title": title, "reason": "insufficient_resources", "detail": f"required_memory_mb={required_memory} > available_memory_mb={available_memory}"})
            continue

        base_priority = float(g.get("priority", 0.0))
        applied = [r for r in active_revisions if r.get("goal_id") == gid]
        revision_delta = round(sum(float(r.get("priority_delta", 0.0)) for r in applied), 6)
        effective_priority = round(base_priority + revision_delta, 6)
        factors: dict[str, float] = {"priority": base_priority, "reflection_revision": revision_delta, "effective_priority": effective_priority}
        score = WEIGHTS["priority"] * effective_priority
        if event_goal_id == gid and signal in {"progress", "threat"} and appraisal.get("emotions"):
            dominant = max(appraisal["emotions"], key=lambda e: float(e.get("intensity", 0.0)))
            valence = 1.0 if dominant.get("valence") == "Positive" else -1.0
            intensity = min(1.0, float(dominant.get("intensity", 0.0) or 0.0) / 10.0)
            factors["appraisal"] = round(valence * intensity, 6)
            score += WEIGHTS["appraisal"] * valence * intensity
        if g.get("due_at"):
            due = _parse_due(g["due_at"])
            remaining = max(0.0, (due - now).total_seconds())
            urgency = round(1.0 / (1.0 + remaining / 60.0), 6)
            factors["urgency"] = urgency
            score += WEIGHTS["urgency"] * urgency
        candidates.append(
            {
                "goal_id": gid,
                "title": title,
                "score": round(score, 6),
                "factors": factors,
                "revisions_applied": [str(r.get("revision_id")) for r in applied],
            }
        )

    candidates.sort(key=lambda x: (-x["score"], x["goal_id"]))
    selected = candidates[0]["goal_id"] if candidates else None
    if candidates:
        best = candidates[0]
        for c in candidates[1:]:
            detail = f"lower_score: score {c['score']} < selected {best['goal_id']} score {best['score']} (gap {round(best['score'] - c['score'], 6)})"
            c["excluded_reason"] = {"reason": "lower_score", "detail": detail}
            excluded.append({"goal_id": c["goal_id"], "title": c["title"], "reason": "lower_score", "detail": detail, "score": c["score"], "selected_score": best["score"]})
    return {
        "weights": WEIGHTS,
        "factors": ["priority", "appraisal", "urgency", "reflection_revision"],
        "candidates": candidates,
        "selected": selected,
        "excluded": excluded,
    }
