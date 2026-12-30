"""只读运行总览：从枢机的权威 PostgreSQL/G1 账本读取真实状态。

这里不做任何写入或模型调用，也不把本地受控运行冒充为外部第三方认证、
独立科学结论或完整产品终态。真实主体使用与独立只读复核原件归档于
docs/ARCHITECTURE.md。网关与网页只展示本模块读出的事实。
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from .continuity import ContinuityKernel

SUBJECT_ID = "self:huiji"

BOUNDARY = (
    "本页只读本机真实 PostgreSQL/G1 账本：主体为已登记的枢机 self:huiji；"
    "本地模型、Temporal、OpenFGA/OPA、AppContainer、PG、SeaweedFS 与网页都是真实受控组件。"
    "本地架构与受控组件已接通；"
    "统计与模型输出不冒充意识证明、独立科学结论、外部第三方认证、生产高可用或完整产品终态，长期真实使用与后续深化继续。"
)


def _payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    return payload if isinstance(payload, dict) else {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _first(mapping: dict[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return default


def _literal(value: Any) -> dict[str, Any]:
    """Decode a locally persisted Python-literal mapping without evaluating code."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, str):
        return {}
    try:
        parsed = ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def build_runtime_view(store, *, subject_id: str = SUBJECT_ID) -> dict[str, Any]:
    """Build a UI-safe overview strictly from domain events and continuity state."""
    events = store.list_events(subject_id)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        grouped[str(event.get("event_type") or "")].append(_payload(event))
    counts = Counter(str(event.get("event_type") or "") for event in events)

    def rows(kind: str) -> list[dict[str, Any]]:
        return grouped.get(kind, [])

    def latest(kind: str) -> dict[str, Any]:
        items = rows(kind)
        return items[-1] if items else {}

    def recent(items: list[dict[str, Any]], n: int = 50) -> list[dict[str, Any]]:
        """最近 n 条，按最新在前；只读快照，不回写账本。"""
        return list(reversed(items[-n:]))

    observations = rows("g2.observation")
    decisions = rows("g2.decision")
    deliberations = rows("g2.deliberation")
    reflections = rows("g2.reflection")
    revisions = rows("g2.focus_revision")
    retractions = rows("g2.focus_revision_retraction")
    retracted_ids = {
        _text(item.get("target_revision_id"))
        for item in retractions
        if _text(item.get("status", "retracted")) == "retracted"
    }
    active_revisions = [
        item
        for item in revisions
        if _text(item.get("status", "active")) == "active" and _text(item.get("revision_id")) not in retracted_ids
    ]
    last_decision = decisions[-1] if decisions else {}
    last_deliberation = deliberations[-1] if deliberations else {}
    last_reflection = reflections[-1] if reflections else {}
    last_revision = active_revisions[-1] if active_revisions else {}
    last_observation = observations[-1] if observations else {}
    goals = rows("g2.goal_registered")

    action_rows = store.list_actions(subject_id)
    action_rows = sorted(action_rows, key=lambda item: str(item.get("created_at") or ""))
    latest_action = action_rows[-1] if action_rows else {}
    action_id = _text(_first(latest_action, "action_id", "id"))
    policy_rows = [p for p in rows("g3.policy_decision") if _text(_first(p, "action_id", "intent_id")) == action_id]
    receipt_rows = [p for p in rows("g3.receipt") if _text(_first(p, "intent_id", "action_id")) == action_id]
    readback_rows = [p for p in rows("g3.readback") if _text(_first(p, "action_id", "intent_id")) == action_id]
    reconcile_rows = [p for p in rows("g3.reconciliation") if _text(_first(p, "action_id", "intent_id")) == action_id]
    attempt_rows = [p for p in rows("action.attempted") if _text(p.get("action_id")) == action_id]
    policy = policy_rows[-1] if policy_rows else {}
    receipt = receipt_rows[-1] if receipt_rows else {}
    readback = readback_rows[-1] if readback_rows else {}
    reconciliation = reconcile_rows[-1] if reconcile_rows else {}
    attempt = attempt_rows[-1] if attempt_rows else {}
    action_status_counts = Counter(_text(item.get("status") or "unknown") for item in action_rows)
    recent_actions = [
        {
            "action_id": _text(_first(item, "action_id", "id")),
            "kind": _text(item.get("kind")),
            "target": _text(item.get("target")),
            "status": _text(item.get("status") or "unknown"),
            "created_at": _text(item.get("created_at")),
            "updated_at": _text(item.get("updated_at")),
            "result_status": _text((item.get("result") or {}).get("reconciliation_status") if isinstance(item.get("result"), dict) else ""),
            "error": _text(item.get("error")),
        }
        for item in action_rows[-8:]
    ]

    workflow_id = ""
    workflow_status = ""
    observation_content = _text(last_observation.get("content"))
    if "Temporal=" in observation_content:
        after = observation_content.split("Temporal=", 1)[1]
        temporal_segment = after.split("；", 1)[0].strip()
        workflow_id = temporal_segment.split()[0] if temporal_segment else ""
        if "状态=" in temporal_segment:
            workflow_status = temporal_segment.split("状态=", 1)[1].strip()
    deliberation_model = _literal(last_deliberation.get("model"))

    # Continuity is read from the same G1 events; no memory or other write path is invoked.
    continuity = ContinuityKernel(store, subject_id=subject_id)
    summary = continuity.state_summary()
    active_binding = summary.get("active_binding") or {}
    autobiography = summary.get("autobiography") or {}
    snapshot = summary.get("snapshot") or {}
    trait_profile = summary.get("trait_profile") or {}
    runtime_memories = [
        memory
        for memory in store.list_memories(subject_id)
        if str(memory.get("source") or "").startswith("runtime://g4-live/")
    ]

    pack_events = rows("g5.reproduction_pack.created")
    last_pack = pack_events[-1] if pack_events else {}
    verified_events = rows("g5.reproduction_verified")
    run_rows = rows("g5.run.recorded")
    drafts = rows("g5.workshop.draft.created")
    comparisons = rows("g5.workshop.comparison.created")
    last_draft = drafts[-1] if drafts else {}
    last_comparison = comparisons[-1] if comparisons else {}
    pack_verifications = [v for v in verified_events if _text(v.get("pack_id")) == _text(last_pack.get("pack_id"))]

    return {
        "subject_id": subject_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "PostgreSQL / G1 domain_events（权威账本，只读）",
        "total_events": len(events),
        "event_counts": dict(sorted(counts.items())),
        "boundary": BOUNDARY,
        "cognition": {
            "counts": {
                "goals": len(goals),
                "observations": len(observations),
                "appraisals": len(rows("g2.appraisal")),
                "attention": len(rows("g2.attention")),
                "deliberations": len(deliberations),
                "decisions": len(decisions),
                "reflections": len(reflections),
                "focus_revisions": len(revisions),
                "active_focus_revisions": len(active_revisions),
                "retracted_focus_revisions": len(revisions) - len(active_revisions),
            },
            "goals": [
                {
                    "goal_id": _text(item.get("goal_id")),
                    "title": _text(item.get("title")),
                    "status": _text(item.get("status")),
                    "priority": item.get("priority"),
                    "due_at": item.get("due_at"),
                    "created_at": _text(item.get("created_at")),
                }
                for item in goals
            ],
            "latest_observation": {
                "record_id": _text(_first(last_observation, "record_id", "observation_id")),
                "source": _text(last_observation.get("source")),
                "signal": _text(last_observation.get("signal")),
                "content": observation_content,
                "occurred_at": _text(_first(last_observation, "occurred_at", "recorded_at")),
            },
            "latest_deliberation": {
                "deliberation_id": _text(last_deliberation.get("deliberation_id")),
                "engine": _text(last_deliberation.get("engine")),
                "real_model_call": bool(last_deliberation.get("real_model_call")),
                "model_name": _text(deliberation_model.get("name")),
                "provider": _text(deliberation_model.get("provider")),
                "base_url": _text(deliberation_model.get("base_url")),
                "attempts": deliberation_model.get("attempts"),
                "usage": deliberation_model.get("usage") if isinstance(deliberation_model.get("usage"), dict) else {},
                "model_choice": _text(last_deliberation.get("model_choice")),
                "rationale": _text(last_deliberation.get("rationale")),
                "confidence": last_deliberation.get("confidence"),
                "created_at": _text(last_deliberation.get("created_at")),
            },
            "latest_decision": {
                "decision_id": _text(last_decision.get("decision_id")),
                "action": _text(last_decision.get("action")),
                "option_id": _text(last_decision.get("option_id")),
                "rationale": _text(last_decision.get("rationale")),
                "confidence": last_decision.get("confidence"),
                "selected_by": _text(last_decision.get("selected_by")),
                "model_name": _text(last_decision.get("model_name")),
                "created_at": _text(last_decision.get("created_at")),
            },
            "latest_reflection": {
                "reflection_id": _text(last_reflection.get("reflection_id")),
                "expected": _text(last_reflection.get("expected")),
                "observed": _text(last_reflection.get("observed")),
                "discrepancy": bool(last_reflection.get("discrepancy")),
                "revision_candidate": _text(last_reflection.get("revision_candidate")),
                "created_at": _text(last_reflection.get("created_at")),
            },
            "latest_revision": {
                "revision_id": _text(last_revision.get("revision_id")),
                "kind": _text(last_revision.get("kind")),
                "status": _text(last_revision.get("status")),
                "priority_delta": last_revision.get("priority_delta"),
                "reason": _text(last_revision.get("reason")),
                "goal_id": _text(last_revision.get("goal_id")),
                "created_at": _text(last_revision.get("created_at")),
            },
            "decisions": [
                {
                    "decision_id": _text(d.get("decision_id")),
                    "goal_id": _text(d.get("goal_id")),
                    "action": _text(d.get("action")),
                    "option_id": _text(d.get("option_id")),
                    "model_choice": _text(d.get("model_choice")),
                    "rationale": _text(d.get("rationale")),
                    "confidence": d.get("confidence"),
                    "selected_by": _text(d.get("selected_by")),
                    "model_name": _text(d.get("model_name")),
                    "deliberation_id": _text(d.get("deliberation_id")),
                    "created_at": _text(d.get("created_at")),
                }
                for d in recent(decisions)
            ],
            "deliberations": [
                {
                    "deliberation_id": _text(x.get("deliberation_id")),
                    "attention_id": _text(x.get("attention_id")),
                    "observation_id": _text(x.get("observation_id")),
                    "engine": _text(x.get("engine")),
                    "real_model_call": bool(x.get("real_model_call")),
                    "model_choice": _text(x.get("model_choice")),
                    "rationale": _text(x.get("rationale")),
                    "confidence": x.get("confidence"),
                    "created_at": _text(x.get("created_at")),
                }
                for x in recent(deliberations)
            ],
            "reflections": [
                {
                    "reflection_id": _text(r.get("reflection_id")),
                    "decision_id": _text(r.get("decision_id")),
                    "observation_id": _text(r.get("observation_id")),
                    "expected": _text(r.get("expected")),
                    "observed": _text(r.get("observed")),
                    "discrepancy": bool(r.get("discrepancy")),
                    "revision_candidate": _text(r.get("revision_candidate")),
                    "created_at": _text(r.get("created_at")),
                }
                for r in recent(reflections)
            ],
            "attention": [
                {
                    "attention_id": _text(a.get("attention_id")),
                    "observation_id": _text(a.get("observation_id")),
                    "selected": _text(a.get("selected")),
                    "excluded": list(a.get("excluded") or []),
                    "candidates": [
                        {
                            "candidate_id": _text(c.get("candidate_id") or c.get("goal_id")),
                            "title": _text(c.get("title")),
                            "score": c.get("score"),
                            "reason": _text(c.get("reason") or c.get("exclusion_reason")),
                        }
                        for c in (a.get("candidates") or [])
                    ],
                    "created_at": _text(a.get("created_at")),
                }
                for a in recent(rows("g2.attention"))
            ],
        },
        "actions": {
            "counts": {"total": len(action_rows), **dict(sorted(action_status_counts.items()))},
            "latest": {
                "action_id": action_id,
                "kind": _text(latest_action.get("kind")),
                "target": _text(latest_action.get("target")),
                "status": _text(latest_action.get("status") or "unknown"),
                "created_at": _text(latest_action.get("created_at")),
                "updated_at": _text(latest_action.get("updated_at")),
                "error": _text(latest_action.get("error")),
                "adapter": _text(attempt.get("adapter")),
                "policy": {
                    "effect": _text(policy.get("effect")),
                    "policy_version": _text(policy.get("policy_version")),
                    "authorization_id": _text(policy.get("authorization_id")),
                    "decided_at": _text(policy.get("decided_at")),
                },
                "receipt": {
                    "receipt_id": _text(receipt.get("receipt_id")),
                    "stage": _text(reconciliation.get("receipt_stage")),
                    "present": bool(receipt),
                },
                "readback": {
                    "matched": bool(readback.get("matched")),
                    "observer": _text(readback.get("observer")),
                    "readback_id": _text(readback.get("readback_id")),
                    "observed_at": _text(readback.get("observed_at")),
                },
                "reconciliation": {
                    "status": _text(reconciliation.get("status")),
                    "reconciliation_id": _text(reconciliation.get("reconciliation_id")),
                    "reconciled_at": _text(reconciliation.get("reconciled_at")),
                    "notes": _text(reconciliation.get("notes")),
                },
                "workflow_id": workflow_id,
                "workflow_status": workflow_status,
            },
            "recent": recent_actions,
        },
        "continuity": {
            "event_counts": summary.get("event_counts") or {},
            "baseline": {
                "subject_id": _text((summary.get("baseline") or {}).get("subject_id")),
                "display_name": _text((summary.get("baseline") or {}).get("display_name")),
                "kind": _text((summary.get("baseline") or {}).get("kind")),
                "materials_total": (summary.get("baseline") or {}).get("materials_total"),
                "recorded_at": _text((summary.get("baseline") or {}).get("recorded_at")),
            },
            "active_binding": {
                "binding_id": _text(active_binding.get("binding_id")),
                "provider": _text(active_binding.get("provider")),
                "model": _text(active_binding.get("model")),
                "model_label": _text(active_binding.get("model_label")),
                "role": _text(active_binding.get("role")),
                "base_url": _text(active_binding.get("base_url")),
                "reason": _text(active_binding.get("reason")),
                "recorded_at": _text(active_binding.get("recorded_at")),
                "boundary": _text(active_binding.get("boundary")),
            },
            "runtime_memories": [
                {
                    "memory_id": _text(_first(memory, "memory_id", "id")),
                    "memory_type": _text(memory.get("memory_type")),
                    "certainty": _text(memory.get("certainty")),
                    "source": _text(memory.get("source")),
                    "content": _text(memory.get("content")),
                    "status": _text(memory.get("status")),
                }
                for memory in runtime_memories[-6:]
            ],
            "autobiography": {
                "autobiography_id": _text(autobiography.get("autobiography_id")),
                "version": autobiography.get("version"),
                "content": _text(autobiography.get("content")),
                "reason": _text(autobiography.get("reason")),
                "recorded_at": _text(autobiography.get("recorded_at")),
                "source_refs": list(autobiography.get("source_refs") or []),
                "value_commitments": list(autobiography.get("value_commitments") or []),
                "boundary": _text(autobiography.get("boundary")),
            },
            "trait_profile": {
                "version": trait_profile.get("version"),
                "observations": list(trait_profile.get("observations") or []),
                "recorded_at": _text(trait_profile.get("recorded_at")),
                "boundary": _text(trait_profile.get("boundary")),
            },
            "skill_versions": [
                {
                    "skill_version_id": _text(item.get("skill_version_id")),
                    "skill_id": _text(item.get("skill_id")),
                    "version": item.get("version"),
                    "description": _text(item.get("description")),
                    "status": _text(item.get("status")),
                    "evidence_refs": list(item.get("evidence_refs") or []),
                }
                for item in (summary.get("skill_versions") or [])
            ],
            "snapshot": {
                "snapshot_id": _text(snapshot.get("snapshot_id")),
                "version": snapshot.get("version"),
                "captured_at": _text(snapshot.get("captured_at")),
                "snapshot_digest": _text(snapshot.get("snapshot_digest")),
                "model_label": _text(snapshot.get("model_label")),
                "note": _text(snapshot.get("note")),
                "skill_version_ids": list(snapshot.get("skill_version_ids") or []),
                "commitment_ids": list(snapshot.get("commitment_ids") or []),
            },
        },
        "research": {
            "counts": {
                "questions": len(rows("g5.question.created")),
                "hypotheses": len(rows("g5.hypothesis.added")),
                "preregistrations": len(rows("g5.preregistration.frozen")),
                "deviations": len(rows("g5.deviation.recorded")),
                "counterexamples": len(rows("g5.counterexample.recorded")),
                "experiments": len(rows("g5.experiment.created")),
                "cutpoints": len(rows("g5.cutpoint.registered")),
                "runs": len(run_rows),
                "findings": len(rows("g5.finding.recorded")),
                "packs": len(pack_events),
                "reproduction_verifications": len(verified_events),
            },
            "latest_pack": {
                "pack_id": _text(last_pack.get("pack_id")),
                "run_id": _text(last_pack.get("run_id")),
                "bundle_sha256": _text(last_pack.get("bundle_sha256")),
                "created_at": _text(last_pack.get("created_at")),
                "verifications_for_pack": len(pack_verifications),
                "verified_modes": [_text(v.get("mode")) for v in pack_verifications],
            },
            "latest_finding": {
                "finding_id": _text(latest("g5.finding.recorded").get("finding_id")),
                "status": _text(latest("g5.finding.recorded").get("status")),
                "statement": _text(latest("g5.finding.recorded").get("statement")),
            },
        },
        "workshop": {
            "counts": {
                "drafts": len(drafts),
                "comparisons": len(comparisons),
                "contributions": len(rows("g5.workshop.contribution.recorded")),
                "restorations": len(rows("g5.workshop.draft.restored")),
                "artifacts": len(rows("g5.workshop.artifact.stored")),
            },
            "latest_draft": {
                "draft_id": _text(last_draft.get("draft_id")),
                "root_draft_id": _text(last_draft.get("root_draft_id")),
                "version": last_draft.get("version"),
                "title": _text(last_draft.get("title")),
                "description": _text(last_draft.get("description")),
                "created_at": _text(last_draft.get("created_at")),
            },
            "latest_comparison": {
                "comparison_id": _text(last_comparison.get("comparison_id")),
                "base_version": last_comparison.get("base_version"),
                "target_version": last_comparison.get("target_version"),
                "summary": _text(last_comparison.get("summary")),
                "created_at": _text(last_comparison.get("created_at")),
            },
        },
    }
