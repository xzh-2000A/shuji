"""G4 连续性校准的检查点：冻结当前自传/承诺/技能/修订/绑定视图并在账本留痕。

检查点用于跨天重启、换装试验与回退前后核对“哪些内容必须保持不变、哪些绑定允许变化”。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Mapping

from huiji_kernel.continuity import ContinuityKernel, canonical_json, iso, utc_now


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def capture_checkpoint(kernel: ContinuityKernel, label: str) -> dict[str, Any]:
    """Capture a durable continuity checkpoint into the continuity ledger."""
    summary = kernel.state_summary()
    auto = summary.get("autobiography") or {}
    snap = summary.get("snapshot") or {}
    binding = summary.get("active_binding") or {}
    skills = summary.get("skill_versions") or []
    profile = summary.get("trait_profile") or {}
    checkpoint_id = f"checkpoint-{uuid.uuid4().hex}"
    immutable = {
        "subject_id": summary.get("subject_id"),
        "autobiography_id": auto.get("autobiography_id"),
        "autobiography_sha256": auto.get("content_sha256"),
        "value_commitments": list(auto.get("value_commitments") or []),
        "value_commitments_digest": auto.get("value_commitments_digest"),
        "skill_versions": [{"skill_id": s.get("skill_id"), "version": s.get("version"), "skill_version_id": s.get("skill_version_id"), "status": s.get("status")} for s in skills],
        "trait_profile_id": profile.get("profile_id"),
        "trait_profile_version": profile.get("version"),
        "memory_revision_ids": [r.get("revision_id") for r in kernel.memory_revisions()],
        "snapshot_id": snap.get("snapshot_id"),
        "snapshot_digest": snap.get("snapshot_digest"),
        "applied_revision_ids": list(snap.get("applied_revision_ids") or []),
    }
    binding_view = {
        "binding_id": binding.get("binding_id"),
        "provider": binding.get("provider"),
        "model": binding.get("model"),
        "model_label": binding.get("model_label"),
    }
    record = {
        "checkpoint_id": checkpoint_id,
        "label": label,
        "captured_at": iso(kernel.clock()),
        "subject_id": kernel.subject_id,
        "immutable": immutable,
        "immutable_digest": _sha(immutable),
        "binding": binding_view,
        "boundary": "检查点冻结内容是自传/承诺/技能/修订/快照的账本投影摘要；binding 是推理引擎绑定，不是主体身份，允许在换装试验与回退时变化。",
    }
    stored = kernel.record_event("g4.epoch_checkpoint", record, aggregate_id=checkpoint_id)
    return stored


def verify_checkpoint(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Compare the immutable continuity fields of two checkpoints, ignoring model binding."""
    b = before.get("immutable") if isinstance(before.get("immutable"), Mapping) else before
    a = after.get("immutable") if isinstance(after.get("immutable"), Mapping) else after
    if not isinstance(b, Mapping) or not isinstance(a, Mapping):
        raise ValueError("checkpoints must contain immutable mappings")
    compare_fields = (
        "subject_id",
        "autobiography_id",
        "autobiography_sha256",
        "value_commitments",
        "value_commitments_digest",
        "skill_versions",
        "trait_profile_id",
        "trait_profile_version",
        "snapshot_id",
        "snapshot_digest",
        "applied_revision_ids",
    )
    differences: list[dict[str, Any]] = []
    for field in compare_fields:
        if b.get(field) != a.get(field):
            differences.append({"field": field, "before": b.get(field), "after": a.get(field)})
    # memory_revision_ids may grow after a new revision; require every earlier revision to remain present.
    before_revs = list(b.get("memory_revision_ids") or [])
    after_revs = list(a.get("memory_revision_ids") or [])
    missing = [r for r in before_revs if r not in after_revs]
    if missing:
        differences.append({"field": "memory_revision_ids", "before": before_revs, "after": after_revs, "missing": missing})
    binding_changed = before.get("binding") != after.get("binding")
    return {
        "preserved": not differences,
        "immutable_digest_equal": _sha(a) == _sha(b),
        "differences": differences,
        "compared_fields": list(compare_fields) + ["memory_revision_ids(prefix-preserved)"],
        "binding_changed": binding_changed,
        "before_binding": dict(before.get("binding") or {}),
        "after_binding": dict(after.get("binding") or {}),
        "boundary": "preserved=true 只说明检查点列出的账本内容投影未变；模型绑定变化单独列出，不要求绑定不变。",
    }
