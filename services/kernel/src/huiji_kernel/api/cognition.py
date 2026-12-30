"""R1 认知构造十二类对象的一等只读视图（观察、经历、情感评价、目标、记忆、猜测、行动、结果、反例、修订、技能、连续性）。

落点依据 docs/09 §7：services/kernel/src/huiji_kernel/api（内核对外 API）；
原 services/kernel/src/huiji_kernel/cognition_view.py 于 2026-12-27 归位到本模块，口径与函数名不变。

只读现行持久账本（G1Store → domain_events / memories / actions）拼出十二类对象，不另设第二份数据源、
不新建表、不新建聚合类型；每一类都给出它在本栈中已经落在哪个权威记录上。猜测（g2.guess）与反例
（g2.counterexample）是 G2 内核事件，经历是 memories.memory_type="experience"，行动/结果是 G3 的
actions 行与 g3.receipt / g3.readback / g3.reconciliation 事件，技能与连续性是 G4 的
g4.skill_version / g4.continuity_snapshot 事件。与 runtime_view.py / self_view.py 同为内核只读视图。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..models import SUBJECT_ID

TWELVE_KINDS: tuple[str, ...] = (
    "observation",
    "experience",
    "appraisal",
    "goal",
    "memory",
    "guess",
    "action",
    "result",
    "counterexample",
    "revision",
    "skill",
    "continuity",
)

KIND_LABELS: dict[str, str] = {
    "observation": "观察",
    "experience": "经历",
    "appraisal": "情感评价",
    "goal": "目标",
    "memory": "记忆",
    "guess": "猜测",
    "action": "行动",
    "result": "结果",
    "counterexample": "反例",
    "revision": "修订",
    "skill": "技能",
    "continuity": "连续性",
}

# 每类对象在现行账本里的权威落点（供视图与文档对照，不参与写入）。
KIND_SOURCES: dict[str, str] = {
    "observation": "G1 domain_events: g2.observation（内核记录观察，含来自 DSH 与运行栈的自述）",
    "experience": "G1 memories: memory_type=experience（经历，不可变追加；huiji_kernel.memory.experiences.record_experience）",
    "appraisal": "G1 domain_events: g2.appraisal（每轮评价；情绪状态另见 g2.affect_state）",
    "goal": "G1 domain_events: g2.goal_registered（登记目标）",
    "memory": "G1 memories: experience / knowledge / interpretation（来源、确定性、版本在账本）",
    "guess": "G1 domain_events: g2.guess（可错预测；status=open|challenged；huiji_kernel.deliberation.epistemic.record_guess）",
    "action": "G1 actions 行（真实行动记录）",
    "result": "G1 domain_events: g3.receipt / g3.readback / g3.reconciliation（回执、独立回读、对账）",
    "counterexample": "G1 domain_events: g2.counterexample（否定某条猜测的证据；原猜测保留；huiji_kernel.deliberation.epistemic.record_counterexample）",
    "revision": "G1 domain_events: g2.focus_revision（及撤回 g2.focus_revision_retraction）、g4.memory_revision",
    "skill": "G1 domain_events: g4.skill_version（技能版本，旧版保留）",
    "continuity": "G1 domain_events: g4.continuity_snapshot（连续性快照）",
}


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _truncate(text: Any, limit: int) -> tuple[str, bool]:
    value = str(text or "")
    if len(value) <= limit:
        return value, False
    return value[: limit - 1] + "…", True


def build_cognition_objects(
    store,
    subject_id: str = SUBJECT_ID,
    *,
    memory_limit: int = 200,
    content_limit: int = 600,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """把账本读成十二类对象；只读，不改任何事件或行。"""
    events = store.list_events(subject_id)
    by_type: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        event_type = str(event.get("event_type") or "")
        payload = event.get("payload")
        if isinstance(payload, dict):
            by_type.setdefault(event_type, []).append(dict(payload))

    # --- 反例与猜测 -----------------------------------------------------------
    counterexamples = by_type.get("g2.counterexample", [])
    refuted: dict[str, list[str]] = {}
    for c in counterexamples:
        refuted.setdefault(str(c.get("hypothesis_ref") or ""), []).append(str(c.get("counterexample_id") or ""))
    guesses: list[dict[str, Any]] = []
    for payload in by_type.get("g2.guess", []):
        item = dict(payload)
        item["challenged_by"] = refuted.get(str(item.get("guess_id") or ""), [])
        item["status"] = "challenged" if item["challenged_by"] else str(item.get("status") or "open")
        guesses.append(item)

    # --- 经历 / 记忆 ----------------------------------------------------------
    memories = [dict(m) for m in store.list_memories(subject_id)]
    experiences = [{**dict(m), "layer": "experience"} for m in memories if m.get("memory_type") == "experience"]
    memory_counts: dict[str, int] = {}
    for m in memories:
        key = str(m.get("memory_type") or "unknown")
        memory_counts[key] = memory_counts.get(key, 0) + 1
    recent = memories[-max(1, int(memory_limit)):]
    memory_items: list[dict[str, Any]] = []
    for m in recent:
        item = dict(m)
        excerpt, truncated = _truncate(item.get("content"), content_limit)
        item["content_excerpt"] = excerpt
        item["content_truncated"] = truncated
        memory_items.append(item)

    # --- 修订 ---------------------------------------------------------------
    retractions = by_type.get("g2.focus_revision_retraction", [])
    retracted_targets = {
        str(r.get("target_revision_id"))
        for r in retractions
        if str(r.get("status") or "retracted") == "retracted"
    }
    revisions: list[dict[str, Any]] = []
    for payload in by_type.get("g2.focus_revision", []):
        item = dict(payload)
        item["revision_source"] = "focus"
        item["retracted"] = str(item.get("revision_id") or "") in retracted_targets
        revisions.append(item)
    for payload in by_type.get("g4.memory_revision", []):
        item = dict(payload)
        item["revision_source"] = "memory"
        revisions.append(item)

    # --- 行动 / 结果 ----------------------------------------------------------
    actions = [dict(a) for a in store.list_actions(subject_id)]
    results: list[dict[str, Any]] = []
    for stage, event_type in (("receipt", "g3.receipt"), ("readback", "g3.readback"), ("reconciliation", "g3.reconciliation")):
        for payload in by_type.get(event_type, []):
            item = dict(payload)
            item["stage"] = stage
            item["event_type"] = event_type
            results.append(item)

    objects: dict[str, list[dict[str, Any]]] = {
        "observation": by_type.get("g2.observation", []),
        "experience": experiences,
        "appraisal": by_type.get("g2.appraisal", []),
        "goal": by_type.get("g2.goal_registered", []),
        "memory": memory_items,
        "guess": guesses,
        "action": actions,
        "result": results,
        "counterexample": counterexamples,
        "revision": revisions,
        "skill": by_type.get("g4.skill_version", []),
        "continuity": by_type.get("g4.continuity_snapshot", []),
    }
    initiatives = by_type.get("g2.self_initiated", [])
    counts = {kind: len(objects[kind]) for kind in TWELVE_KINDS}
    counts["memory_total"] = len(memories)
    counts["memory_by_type"] = memory_counts
    counts["initiatives"] = len(initiatives)
    return {
        "ok": True,
        "subject_id": subject_id,
        "generated_at": generated_at or _utc_iso(),
        "kinds": list(TWELVE_KINDS),
        "labels": dict(KIND_LABELS),
        "sources": dict(KIND_SOURCES),
        "counts": counts,
        "objects": objects,
        "initiatives": initiatives,
        "retractions": retractions,
        "affect_state": (by_type.get("g2.affect_state") or [None])[-1],
        "boundary": (
            "本视图只读现行账本，不改写任何记录；猜测标注 epistemic_status=guessed 且不是事实；"
            "反例只否定对应猜测，原猜测保留；修订可被追加撤回且原记录保留；经历是 memories 中 memory_type=experience 的不可变追加。"
        ),
    }
