"""G4 Temporal activity: record a real cross-day continuity review against the G1 ledger.

Runs in the worker process. Reads the snapshot frozen before the wait, verifies that the
subject's autobiography / value commitments / skill versions are unchanged in the durable
ledger after the real calendar-day boundary and worker/dev-server restart, and appends the
review result. It never fabricates a new snapshot or edits old records.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from temporalio import activity

SHANGHAI = timezone(timedelta(hours=8))


def _local_date(value: str) -> str:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(SHANGHAI).date().isoformat()


@activity.defn(name="huiji.g4.RecordContinuityReview")
def continuity_review_activity(payload: dict) -> dict:
    import os

    from huiji_kernel.continuity import ContinuityKernel, iso, utc_now
    from huiji_ledger import G1Store

    db_url = os.environ.get("HUIJI_G4_DB_URL", "")
    if not db_url:
        raise RuntimeError("HUIJI_G4_DB_URL is required for G4 continuity review activity")
    if payload.get("subject_id") != "self:huiji":
        raise RuntimeError("G4 continuity review activity only accepts subject self:huiji")
    review_id = str(payload.get("review_id") or "")
    snapshot_id = str(payload.get("snapshot_id") or "")
    if not review_id or not snapshot_id:
        raise RuntimeError("review_id and snapshot_id are required")
    store = G1Store(db_url)
    try:
        kernel = ContinuityKernel(store)
        snapshot = kernel.get_snapshot(snapshot_id)
        if snapshot is None:
            raise RuntimeError(f"frozen snapshot not found: {snapshot_id}")
        summary = kernel.state_summary()
        auto = summary.get("autobiography") or {}
        baseline = summary.get("baseline") or {}
        latest = summary.get("snapshot") or {}
        binding = summary.get("active_binding") or {}
        current_skill_ids = [s.get("skill_version_id") for s in summary.get("skill_versions") or []]
        fired_at = iso(utc_now())
        checks = [
            {"name": "subject_registered", "passed": baseline.get("subject_id") == kernel.subject_id == "self:huiji", "detail": f"subject_id={kernel.subject_id} baseline={baseline.get('subject_id')!r}"},
            {"name": "snapshot_still_present", "passed": latest.get("snapshot_id") == snapshot_id and latest.get("snapshot_digest") == snapshot.get("snapshot_digest"), "detail": f"latest_snapshot={latest.get('snapshot_id')} digest_equal={latest.get('snapshot_digest') == snapshot.get('snapshot_digest')}"},
            {"name": "autobiography_unchanged", "passed": auto.get("autobiography_id") == snapshot.get("autobiography_id") and auto.get("content_sha256") == snapshot.get("autobiography_sha256"), "detail": f"autobiography_id={auto.get('autobiography_id')} sha_equal={auto.get('content_sha256') == snapshot.get('autobiography_sha256')}"},
            {"name": "value_commitments_unchanged", "passed": list(auto.get("value_commitments") or []) == list(snapshot.get("value_commitments") or []), "detail": f"count={len(auto.get('value_commitments') or [])}"},
            {"name": "skill_versions_unchanged", "passed": current_skill_ids == list(snapshot.get("skill_version_ids") or []), "detail": f"skill_versions={current_skill_ids}"},
            {"name": "model_binding_recorded", "passed": bool(binding.get("binding_id")) and binding.get("subject_id") == kernel.subject_id, "detail": f"binding_id={binding.get('binding_id')} model_label={binding.get('model_label')}"},
        ]
        preserved = all(c["passed"] for c in checks)
        record: dict[str, Any] = {
            "review_id": review_id,
            "subject_id": kernel.subject_id,
            "started_at": payload.get("started_at_iso"),
            "fire_at": payload.get("fire_at_iso"),
            "workflow_fired_at": payload.get("fired_at_iso"),
            "activity_recorded_at": fired_at,
            "calendar_tz": "Asia/Shanghai (+08:00 fixed)",
            "start_local_date": _local_date(str(payload.get("started_at_iso"))),
            "fired_local_date": _local_date(str(payload.get("fired_at_iso"))),
            "crossed_calendar_day": _local_date(str(payload.get("started_at_iso"))) != _local_date(str(payload.get("fired_at_iso"))),
            "waited_seconds": payload.get("waited_seconds"),
            "worker_restarted_before_fire": bool(payload.get("worker_restarted_before_fire")),
            "snapshot_id": snapshot_id,
            "snapshot_digest": snapshot.get("snapshot_digest"),
            "active_binding": {k: binding.get(k) for k in ("binding_id", "provider", "model", "model_label", "subject_id")},
            "checks": checks,
            "continuity_preserved": preserved,
            "workflow_id": payload.get("workflow_id"),
            "run_id": payload.get("run_id"),
            "event_types_observed": sorted({str(e.get("event_type")) for e in kernel.events()}),
            "boundary": "本次跨天评审记录的是冻结快照所列内容在真实日历跨天与重启后的账本连续性；不把该记录当作主观体验或科学效度证明。",
        }
        if not preserved:
            raise RuntimeError(f"continuity checks failed before recording review: {[c['name'] for c in checks if not c['passed']]}")
        stored = kernel.record_event("g4.cross_day_review", record, aggregate_id=review_id)
    finally:
        store.close()
    return {**record, "event_id": stored.get("event_id"), "seq": stored.get("seq")}
