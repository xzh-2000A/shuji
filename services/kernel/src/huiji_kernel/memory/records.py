"""一般记忆记录（knowledge / interpretation）：不可变追加到 G1 既有 memories 表。

落点依据 docs/09 §7（services/kernel/src/huiji_kernel/memory）与 docs/08 §5/§7（记忆带来源、验证状态，可撤不删）。
经历仍走 memory.experiences；本模块只承载知识/解释两类，不另造表、不另设聚合类型。
"""
from __future__ import annotations

from typing import Any

from ..models import SUBJECT_ID, uid

_MEMORY_TYPES = ("knowledge", "interpretation")
_CERTAINTY = ("unverified", "confirmed", "disputed")


def record_memory(
    ledger,
    *,
    memory_type: str,
    content: str,
    source: str,
    certainty: str = "unverified",
    evidence_refs: list[str] | None = None,
    idempotency_key: str | None = None,
    subject_id: str = SUBJECT_ID,
) -> dict[str, Any]:
    """把一条知识或解释追加为不可变记忆；同键同载荷由 G1 账本幂等重放，同键异载荷拒绝。"""
    if memory_type not in _MEMORY_TYPES:
        raise ValueError("memory_type 只能是 knowledge / interpretation（经历走 record_experience）")
    if certainty not in _CERTAINTY:
        raise ValueError("certainty 只能是 unverified / confirmed / disputed")
    text = str(content or "").strip()
    src = str(source or "").strip()
    if not text or not src:
        raise ValueError("memory requires content and source")
    refs = [str(r) for r in (evidence_refs or [])]
    body = f"{text}\n依据：{', '.join(refs)}" if refs else text
    mem = ledger.add_memory(
        idempotency_key=idempotency_key or f"g2:memory:{uid('k')}",
        memory_type=memory_type,
        source=src[:2000],
        content=body,
        certainty=certainty,
        subject_id=subject_id,
    )
    out = dict(mem)
    out["layer"] = "memory"
    return out
