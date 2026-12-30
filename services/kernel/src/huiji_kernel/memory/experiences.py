"""经历（episodic experience）：不可变追加到 G1 既有 memories 表，memory_type="experience"。

落点依据 docs/09 §7（services/kernel/src/huiji_kernel/memory）与 docs/08 §5/§7（记忆带来源、验证状态，可撤不删）。
不另造表、不另设聚合类型；经历与知识、解释共用同一权威账本，按 memory_type 区分。
"""
from __future__ import annotations

from typing import Any

from ..models import SUBJECT_ID, uid


def record_experience(
    ledger,
    *,
    content: str,
    source: str,
    certainty: str = "unverified",
    evidence_refs: list[str] | None = None,
    idempotency_key: str | None = None,
    subject_id: str = SUBJECT_ID,
) -> dict[str, Any]:
    """把一段亲历的经过追加为不可变 episodic 记忆；同键同载荷由 G1 账本幂等重放，同键异载荷拒绝。"""
    text = str(content or "").strip()
    src = str(source or "").strip()
    if not text or not src:
        raise ValueError("experience requires content and source")
    refs = [str(r) for r in (evidence_refs or [])]
    body = f"{text}\n依据：{', '.join(refs)}" if refs else text
    mem = ledger.add_memory(
        idempotency_key=idempotency_key or f"g2:experience:{uid('k')}",
        memory_type="experience",
        source=src[:2000],
        content=body,
        certainty=certainty,
        subject_id=subject_id,
    )
    out = dict(mem)
    out["layer"] = "experience"
    return out


def list_experiences(ledger, *, subject_id: str = SUBJECT_ID) -> list[dict[str, Any]]:
    """只读列出枢机账本里 memory_type=experience 的既有经历，按账本返回顺序。"""
    return [dict(m) for m in ledger.list_memories(subject_id=subject_id) if m.get("memory_type") == "experience"]
