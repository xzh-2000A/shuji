"""G4 成长与回退的反思投影：记忆修订影响报告与漂移后的回退反思。"""
from __future__ import annotations

import uuid
from typing import Any, Mapping, Sequence

from huiji_kernel.continuity import ContinuityKernel


def apply_memory_revision(
    kernel: ContinuityKernel,
    *,
    previous_memory_id: str,
    new_content: str,
    reason: str,
    source: str,
    certainty: str | None = None,
) -> dict[str, Any]:
    """Revise a real G1 memory version, then record a reflection view of its impact chain."""
    revision = kernel.revise_memory(
        previous_memory_id=previous_memory_id,
        new_content=new_content,
        reason=reason,
        source=source,
        certainty=certainty,
    )
    reflection = record_revision_reflection(kernel, revision["revision_id"])
    return {"revision": revision, "reflection": reflection}


def record_revision_reflection(kernel: ContinuityKernel, revision_id: str) -> dict[str, Any]:
    impact = kernel.revision_impact(revision_id)
    reflection_id = f"revreflect-{uuid.uuid4().hex}"
    text = (
        f"记忆修订 {revision_id} 已把记忆 {impact['previous_memory_id']} 从版本 {impact['previous_version']} 追加到 "
        f"版本 {impact['version']}（新记忆 {impact['memory_id']}）；原因：{impact['reason']}。"
        f"账本中显式记录的下游引用 {len(impact['links'])} 条。"
    )
    return kernel.record_event(
        "g4.revision_reflection",
        {
            "reflection_id": reflection_id,
            "revision_id": revision_id,
            "text": text,
            "impact": impact,
            "boundary": "修订反思是账本投影，不替代对下游效果的独立验证；影响链只含显式记录的引用。",
        },
        aggregate_id=reflection_id,
    )


def build_drift_reflection(
    kernel: ContinuityKernel,
    *,
    drift_id: str,
    rollback_point_id: str,
    rollback_event: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Record a reflection after a real drift detection and rollback decision."""
    drift = next((d for d in kernel.drift_detections() if d.get("drift_id") == drift_id), None)
    if drift is None:
        raise ValueError(f"unknown drift record: {drift_id}")
    point = next((p for p in kernel.rollback_points() if p.get("rollback_id") == rollback_point_id), None)
    if point is None:
        raise ValueError(f"unknown rollback point: {rollback_point_id}")
    reflection_id = f"driftreflect-{uuid.uuid4().hex}"
    text = (
        f"换装试验 {drift.get('trial_id')} 的确定性检查发现漂移（{'; '.join(drift.get('reasons') or [])}）。"
        f"按回退点 {rollback_point_id} 恢复绑定 {point.get('binding', {}).get('model_label')} 与冻结快照 {point.get('snapshot_id')}。"
    )
    return kernel.record_event(
        "g4.drift_reflection",
        {
            "reflection_id": reflection_id,
            "drift_id": drift_id,
            "rollback_point_id": rollback_point_id,
            "rollback_event_id": rollback_event.get("event_id") if isinstance(rollback_event, Mapping) else None,
            "text": text,
            "failed_checks": [c.get("name") for c in drift.get("checks") or [] if not c.get("passed")],
            "boundary": "漂移反思与回退是本次换装试验的工程决定；不声称普遍模型质量结论。",
        },
        aggregate_id=reflection_id,
    )


def reflection_chain(kernel: ContinuityKernel, revision_id: str | None = None) -> list[dict[str, Any]]:
    items = kernel.payloads("g4.revision_reflection")
    if revision_id is not None:
        items = [x for x in items if x.get("revision_id") == revision_id]
    return items


def drift_reflections(kernel: ContinuityKernel) -> list[dict[str, Any]]:
    return kernel.payloads("g4.drift_reflection")
